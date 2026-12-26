"""
Search history for Naukri (Research Agent, Wave 1)

Every search string is one permanent record with a number such as LVS-007.
  Draft     can still be edited
  Approved  a company admin said yes; the text can never change again
  Searched  the search was run on Naukri
  Screened  at least one pasted page was screened for it
A correction is a new record that points to the old one. Nothing is deleted:
the database itself refuses to change an approved text or to delete a record.

The ACTIVE string of a job is the one approved, or marked as searched, last.
A pasted page belongs to it only when it was marked as searched. If a newer
string is approved but not yet marked, the page is saved as "String not
recorded": nothing is guessed, and the link can be set on screen.

Routes (company admins only: modules/access.py and _admin below)
  GET  /api/ra/families                    product + function families
  GET  /api/ra/strings                     history (?mandate_id= &family= &status= &limit= &offset=)
  POST /api/ra/strings                     new draft
  GET  /api/ra/strings/<id>                one string, its changes, results and analyses
  PUT  /api/ra/strings/<id>                edit a draft
  POST /api/ra/strings/<id>/approve        {"confirmed": true, "text": "...", "user_words": "..."}
  POST /api/ra/strings/<id>/searched       {"total_results": 412}
  GET  /api/ra/mandate/<id>                what the screen shows for one job
  POST /api/ra/analyses/<id>/link          {"string_id": 12}   (0 = not recorded)
  GET  /ra-ui.js                           the screen
"""

import hashlib
import json
import os
import re
from functools import wraps

from flask import Blueprint, Response, jsonify, request

from modules import ra_people, register_migration
from modules.shared import effective_company_id, get_db, is_company_admin, login_required, real_user_id, ts

bp = Blueprint('ra_search', __name__, url_prefix='/api/ra')
pages = Blueprint('ra_search_ui', __name__)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

STATUSES = ('Draft', 'Rejected', 'Approved', 'Searched', 'Screened')
RUN = ('Searched', 'Screened')
MAX_TEXT = 6000
EDITABLE = ('text', 'filters', 'angle', 'reason')


@register_migration
def migrate(conn):
    for sql in (
        '''CREATE TABLE IF NOT EXISTS ra_families (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL,
            code TEXT NOT NULL, name TEXT NOT NULL, name_key TEXT NOT NULL, created_at TEXT DEFAULT '',
            UNIQUE (company_id, code), UNIQUE (company_id, name_key)
        )''',
        '''CREATE TABLE IF NOT EXISTS ra_strings (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL,
            number TEXT NOT NULL, family_id INTEGER NOT NULL, seq INTEGER NOT NULL,
            mandate_id INTEGER NOT NULL, role TEXT DEFAULT '', client TEXT DEFAULT '',
            text TEXT NOT NULL, filters TEXT DEFAULT '', angle TEXT DEFAULT '', reason TEXT DEFAULT '',
            text_key TEXT DEFAULT '', repeat_of INTEGER DEFAULT 0, replaces INTEGER DEFAULT 0,
            status TEXT DEFAULT 'Draft', total_results INTEGER,
            created_by INTEGER DEFAULT 0, created_via TEXT DEFAULT '', created_at TEXT DEFAULT '',
            approved_by INTEGER DEFAULT 0, approved_via TEXT DEFAULT '', approved_words TEXT DEFAULT '', approved_at TEXT DEFAULT '',
            searched_by INTEGER DEFAULT 0, searched_at TEXT DEFAULT '', screened_at TEXT DEFAULT '',
            active_at TEXT DEFAULT '', active_seq INTEGER DEFAULT 0,
            UNIQUE (company_id, number)
        )''',
        'CREATE INDEX IF NOT EXISTS idx_ra_strings_m ON ra_strings(company_id, mandate_id, active_seq)',
        'CREATE INDEX IF NOT EXISTS idx_ra_strings_f ON ra_strings(company_id, family_id, seq)',
        'CREATE INDEX IF NOT EXISTS idx_ra_strings_t ON ra_strings(company_id, text_key)',
        '''CREATE TABLE IF NOT EXISTS ra_string_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, string_id INTEGER NOT NULL,
            event TEXT NOT NULL, detail TEXT DEFAULT '', user_id INTEGER DEFAULT 0, via TEXT DEFAULT '', created_at TEXT DEFAULT ''
        )''',
        'CREATE INDEX IF NOT EXISTS idx_ra_events ON ra_string_events(string_id, id)',
        '''CREATE TRIGGER IF NOT EXISTS ra_strings_fixed BEFORE UPDATE OF text, filters, angle, reason, number, mandate_id, company_id,
           replaces ON ra_strings WHEN OLD.status<>'Draft' BEGIN SELECT RAISE(ABORT, 'an approved search string cannot be changed'); END''',
        '''CREATE TRIGGER IF NOT EXISTS ra_strings_keep BEFORE DELETE ON ra_strings
           BEGIN SELECT RAISE(ABORT, 'search strings are never deleted'); END''',
    ):
        conn.execute(sql)
    cols = {r[1] for r in conn.execute('PRAGMA table_info(ext_screen_runs)')}
    if cols and 'string_id' not in cols:
        conn.execute('ALTER TABLE ext_screen_runs ADD COLUMN string_id INTEGER DEFAULT 0')
    # both answer from the index alone, without reading the card texts
    conn.execute('CREATE INDEX IF NOT EXISTS idx_ext_screen_runs_str ON ext_screen_runs(company_id, mandate_id, string_id, group_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_ext_screen_runs_grps ON ext_screen_runs(company_id, group_id, mandate_id, created_at, string_id)')
    conn.commit()
    ra_people.start_worker()


# ══════════════════════════════════════════════════════════════════════════
#  Used by the screening (screen_runs.py, screen_page.py)
# ══════════════════════════════════════════════════════════════════════════
def active(conn, co, mid):
    return conn.execute('SELECT * FROM ra_strings WHERE company_id=? AND mandate_id=? AND active_seq>0 '
                        'ORDER BY active_seq DESC LIMIT 1', (co, mid)).fetchone()


def string_for_page(conn, mid):
    """Id of the string a page pasted now belongs to; 0 = not recorded."""
    try:
        s = active(conn, effective_company_id(), mid)
        return s['id'] if s and s['status'] in RUN else 0
    except Exception as e:
        print('[ra-search] string not read: %s' % e)
        return 0


def mark_screened(conn, sid):
    """Inside the caller's transaction."""
    if sid and conn.execute("UPDATE ra_strings SET status='Screened', screened_at=? WHERE id=? AND status IN ('Approved','Searched')",
                            (ts(), sid)).rowcount:
        _event(conn, sid, 'screened')


def page_summary(conn, mid, run_ids, string_id):
    """One line of facts about the page just screened, for company admins."""
    co = effective_company_id()
    s = conn.execute('SELECT number FROM ra_strings WHERE id=? AND company_id=?', (string_id, co)).fetchone() if string_id else None
    out = {'string': s['number'] if s else '', **ra_people.count(conn, co, 'run_id', run_ids)}
    if not s:
        a = active(conn, co, mid)
        out['waiting'] = a['number'] if a and a['status'] == 'Approved' else ''
    return out


# ══════════════════════════════════════════════════════════════════════════
#  Helpers
# ══════════════════════════════════════════════════════════════════════════
class Bad(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.code = code


def _admin(fn):
    """Company admins only; one connection; a Bad() becomes a clear answer."""
    @wraps(fn)
    @login_required
    def inner(*a, **k):
        if not is_company_admin():
            return jsonify({'ok': False, 'error': 'Only a company admin can use the Research Agent.'}), 403
        conn = get_db()
        try:
            return jsonify({'ok': True, **fn(conn, effective_company_id(), *a, **k)})
        except Bad as e:
            conn.rollback()
            return jsonify({'ok': False, 'error': str(e)}), e.code
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    return inner


def _body():
    d = request.get_json(silent=True)
    return d if isinstance(d, dict) else {}


def _via(d):
    return 'claude' if d.get('via') == 'claude' else 'screen'


def _event(conn, sid, event, detail='', via=''):
    conn.execute('INSERT INTO ra_string_events (company_id, string_id, event, detail, user_id, via, created_at) VALUES (?,?,?,?,?,?,?)',
                 (effective_company_id(), sid, event, str(detail)[:8000], int(real_user_id() or 0), via, ts()))


def _lock(conn):
    conn.commit()
    conn.execute('BEGIN IMMEDIATE')


def _int(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _txt(v, n):
    if isinstance(v, (dict, list)):
        v = json.dumps(v, ensure_ascii=False)
    return str(v or '').strip()[:n]


def text_key(s):
    """Same search? Capitals, spacing and quote style do not matter; the words and their order do."""
    s = re.sub('[\u201c\u201d\u201e]', '"', str(s or '').lower())
    s = re.sub('[\u2018\u2019]', "'", s)
    s = re.sub(r'\s+', ' ', re.sub(r'\s*([()",])\s*', r'\1', s)).strip()
    return hashlib.sha1(s.encode('utf-8')).hexdigest()


def _string(conn, co, sid):
    s = conn.execute('SELECT * FROM ra_strings WHERE id=? AND company_id=?', (sid, co)).fetchone()
    if not s:
        raise Bad('Search string not found.', 404)
    return s


def family_code(name):
    """'LV Sales' -> LVS, 'Solar Project Management' -> SPM, 'Sales' -> SAL"""
    ws = re.findall(r'[A-Za-z0-9]+', name)
    if len(ws) == 1:
        return ws[0][:3].upper()
    return ''.join(w if (w.isupper() and len(w) <= 3) else w[0] for w in ws).upper()[:6]


def _family(conn, co, name):
    name = ' '.join(str(name or '').split())[:60]
    key = ' '.join(re.findall(r'[a-z0-9]+', name.lower()))
    if not key:
        raise Bad('Give the family: product + function, such as "LV Sales".')
    f = conn.execute('SELECT * FROM ra_families WHERE company_id=? AND (name_key=? OR code=?)', (co, key, name.upper())).fetchone()
    if f:
        return f
    base, code, n = family_code(name), family_code(name), 1
    while conn.execute('SELECT 1 FROM ra_families WHERE company_id=? AND code=?', (co, code)).fetchone():
        n += 1
        code = '%s%d' % (base, n)
    cur = conn.execute('INSERT INTO ra_families (company_id, code, name, name_key, created_at) VALUES (?,?,?,?,?)', (co, code, name, key, ts()))
    return conn.execute('SELECT * FROM ra_families WHERE id=?', (cur.lastrowid,)).fetchone()


def _repeat_of(conn, co, key, sid=0):
    r = conn.execute('SELECT id FROM ra_strings WHERE company_id=? AND text_key=? AND id<>? ' + ('AND id<? ' if sid else '')
                     + 'ORDER BY id LIMIT 1', [co, key, sid] + ([sid] if sid else [])).fetchone()
    return r['id'] if r else 0


def public(conn, co, rows, results=True):
    """Rows ready for the screen and for Claude."""
    rows = [dict(r) for r in rows]
    users = {u for r in rows for u in (r['created_by'], r['approved_by'], r['searched_by']) if u}
    names = {}
    for u in users:
        x = conn.execute('SELECT display_name, username FROM users WHERE id=?', (u,)).fetchone()
        names[u] = (x['display_name'] or x['username']) if x else ''
    num = lambda i: (conn.execute('SELECT number FROM ra_strings WHERE id=? AND company_id=?', (i, co)).fetchone() or {'number': ''})['number'] if i else ''
    fams = {f['id']: f for f in conn.execute('SELECT id, code, name FROM ra_families WHERE company_id=?', (co,))}
    acts = {}
    out = []
    for r in rows:
        m = r['mandate_id']
        if m not in acts:
            a = active(conn, co, m)
            acts[m] = a['id'] if a else 0
        f = fams.get(r['family_id'])
        x = {'id': r['id'], 'number': r['number'], 'family': f['name'] if f else '', 'family_code': f['code'] if f else '',
             'mandate_id': m, 'role': r['role'], 'client': r['client'], 'text': r['text'], 'filters': r['filters'],
             'angle': r['angle'], 'reason': r['reason'], 'status': r['status'], 'active': acts[m] == r['id'],
             'repeat_of': num(r['repeat_of']), 'replaces': num(r['replaces']), 'total_results': r['total_results'],
             'created_by': names.get(r['created_by'], ''), 'created_via': r['created_via'], 'created_at': r['created_at'],
             'approved_by': names.get(r['approved_by'], ''), 'approved_via': r['approved_via'],
             'approved_words': r['approved_words'], 'approved_at': r['approved_at'],
             'searched_by': names.get(r['searched_by'], ''), 'searched_at': r['searched_at'], 'screened_at': r['screened_at']}
        if results:
            x['results'] = ra_people.count(conn, co, 'string_id', r['id'])
        out.append(x)
    return out


def _analyses(conn, co, where, args, limit=20):
    rows = conn.execute(
        'SELECT r.group_id AS analysis_id, r.mandate_id, MIN(r.created_at) AS started_at, MAX(r.string_id) AS string_id, s.number AS string '
        'FROM ext_screen_runs r LEFT JOIN ra_strings s ON s.id=r.string_id AND s.company_id=r.company_id '
        'WHERE r.company_id=? AND r.group_id IN (SELECT group_id FROM ext_screen_runs WHERE company_id=? AND ' + where +
        ' GROUP BY group_id ORDER BY group_id DESC LIMIT ?) GROUP BY r.group_id ORDER BY r.group_id DESC', [co, co] + args + [limit])
    return [dict(dict(r), string=r['string'] or '', string_id=r['string_id'] or 0,
                 results=ra_people.count(conn, co, 'group_id', r['analysis_id'])) for r in rows.fetchall()]


# ══════════════════════════════════════════════════════════════════════════
#  Routes
# ══════════════════════════════════════════════════════════════════════════
@bp.route('/families', methods=['GET'])
@_admin
def families(conn, co):
    """Search string families (product + function) with how many strings each has."""
    return {'families': [dict(r) for r in conn.execute(
        'SELECT f.id, f.code, f.name, (SELECT COUNT(*) FROM ra_strings s WHERE s.company_id=f.company_id AND s.family_id=f.id) AS strings '
        'FROM ra_families f WHERE f.company_id=? ORDER BY f.name', (co,))]}


@bp.route('/strings', methods=['GET'])
@_admin
def history(conn, co):
    """Naukri search history with results, newest first. Filter by mandate_id, family (name or code) or status."""
    a = request.args
    where, args = ['s.company_id=?'], [co]
    if a.get('mandate_id'):
        where.append('s.mandate_id=?'); args.append(_int(a.get('mandate_id')))
    if a.get('family'):
        where.append('s.family_id IN (SELECT id FROM ra_families WHERE company_id=? AND (code=? OR name_key=?))')
        args += [co, a.get('family').strip().upper(), ' '.join(re.findall(r'[a-z0-9]+', a.get('family').lower()))]
    if a.get('status'):
        where.append('s.status=?'); args.append(a.get('status').strip().capitalize())
    limit, offset = max(1, min(_int(a.get('limit')) or 20, 50)), max(0, _int(a.get('offset')))
    w = ' AND '.join(where)
    total = conn.execute('SELECT COUNT(*) FROM ra_strings s WHERE ' + w, args).fetchone()[0]
    rows = conn.execute('SELECT s.* FROM ra_strings s WHERE ' + w + ' ORDER BY s.id DESC LIMIT ? OFFSET ?', args + [limit, offset]).fetchall()
    return {'strings': public(conn, co, rows), 'total': total, 'next_offset': offset + limit if offset + limit < total else None}


@bp.route('/strings', methods=['POST'])
@_admin
def create(conn, co):
    d = _body()
    text = str(d.get('text') or '').strip()
    if len(text) < 3:
        raise Bad('The search string is empty.')
    if len(text) > MAX_TEXT:
        raise Bad('The search string is longer than %d characters.' % MAX_TEXT)      # never cut it silently
    old = _string(conn, co, _int(d.get('replaces'))) if d.get('replaces') else None
    mid = _int(d.get('mandate_id')) or (old['mandate_id'] if old else 0)
    m = conn.execute('SELECT id, role, client FROM mandates WHERE id=? AND owner_id=?', (mid, co)).fetchone()
    if not m:
        raise Bad('Mandate not found.', 404)
    if old and old['mandate_id'] != mid:
        raise Bad('A correction must stay on the same mandate.')
    _lock(conn)
    f = _family(conn, co, d.get('family')) if d.get('family') or not old \
        else conn.execute('SELECT * FROM ra_families WHERE id=?', (old['family_id'],)).fetchone()
    seq = (conn.execute('SELECT MAX(seq) FROM ra_strings WHERE company_id=? AND family_id=?', (co, f['id'])).fetchone()[0] or 0) + 1
    key = text_key(text)
    cur = conn.execute('INSERT INTO ra_strings (company_id, number, family_id, seq, mandate_id, role, client, text, filters, angle, reason, '
                       'text_key, repeat_of, replaces, created_by, created_via, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (co, '%s-%03d' % (f['code'], seq), f['id'], seq, mid, m['role'] or '', m['client'] or '', text,
                        _txt(d.get('filters'), 3000), _txt(d.get('angle'), 300), _txt(d.get('reason'), 1000), key, _repeat_of(conn, co, key),
                        old['id'] if old else 0, int(real_user_id() or 0), _via(d), ts()))
    _event(conn, cur.lastrowid, 'created', via=_via(d))
    conn.commit()
    return {'string': public(conn, co, [_string(conn, co, cur.lastrowid)])[0]}


@bp.route('/strings/<int:sid>', methods=['GET'])
@_admin
def one(conn, co, sid):
    """One Naukri search string: its changes, results and the screenings linked to it."""
    s = _string(conn, co, sid)
    ev = conn.execute('SELECT e.event, e.detail, e.via, e.created_at, COALESCE(NULLIF(u.display_name,\'\'), u.username, \'\') AS by '
                      'FROM ra_string_events e LEFT JOIN users u ON u.id=e.user_id WHERE e.string_id=? AND e.company_id=? ORDER BY e.id',
                      (sid, co)).fetchall()
    return {'string': public(conn, co, [s])[0], 'changes': [dict(e) for e in ev],
            'analyses': _analyses(conn, co, 'mandate_id=? AND string_id=?', [s['mandate_id'], sid], 50)}


@bp.route('/strings/<int:sid>', methods=['PUT'])
@_admin
def edit(conn, co, sid):
    d = _body()
    _lock(conn)
    s = _string(conn, co, sid)
    if s['status'] != 'Draft':
        raise Bad('%s is %s, so its text cannot change. Make a correction: a new string that replaces it.'
                  % (s['number'], 'rejected' if s['status'] == 'Rejected' else 'approved'), 409)
    new = {k: _txt(d[k], {'text': MAX_TEXT + 1, 'filters': 3000, 'angle': 300, 'reason': 1000}[k]) for k in EDITABLE if k in d}
    new = {k: v for k, v in new.items() if v != s[k]}
    if 'text' in new:
        if not 3 <= len(new['text']) <= MAX_TEXT:
            raise Bad('The search string must have 3 to %d characters.' % MAX_TEXT)
        new['text_key'] = text_key(new['text'])
        new['repeat_of'] = _repeat_of(conn, co, new['text_key'], sid)
    if new:
        conn.execute('UPDATE ra_strings SET ' + ', '.join(k + '=?' for k in new) + ' WHERE id=?', list(new.values()) + [sid])
        _event(conn, sid, 'edited', json.dumps({'before': {k: s[k] for k in EDITABLE if k in new}}, ensure_ascii=False), _via(d))
    conn.commit()
    return {'string': public(conn, co, [_string(conn, co, sid)])[0]}


def _make_active(conn, co, mid):
    return (conn.execute('SELECT MAX(active_seq) FROM ra_strings WHERE company_id=? AND mandate_id=?', (co, mid)).fetchone()[0] or 0) + 1


@bp.route('/strings/<int:sid>/approve', methods=['POST'])
@_admin
def approve(conn, co, sid):
    d = _body()
    words = _txt(d.get('user_words'), 500)
    if d.get('confirmed') is not True or (_via(d) == 'claude' and not (words and d.get('text'))):
        raise Bad('Not approved. The admin must say yes to this exact string first; send confirmed=true, the text that was shown, and their words in user_words.')
    _lock(conn)
    s = _string(conn, co, sid)
    if s['status'] != 'Draft':
        raise Bad('%s is already %s.' % (s['number'], s['status'].lower()), 409)
    if d.get('text') is not None and str(d.get('text')).strip() != s['text']:
        raise Bad('Not approved: the saved draft is different from the text that was shown. Read %s again.' % s['number'], 409)
    conn.execute("UPDATE ra_strings SET status='Approved', approved_by=?, approved_via=?, approved_words=?, approved_at=?, active_at=?, "
                 'active_seq=? WHERE id=?', (int(real_user_id() or 0), _via(d), words, ts(), ts(), _make_active(conn, co, s['mandate_id']), sid))
    _event(conn, sid, 'approved', words, _via(d))
    conn.commit()
    return {'string': public(conn, co, [_string(conn, co, sid)])[0]}


@bp.route('/strings/<int:sid>/reject', methods=['POST'])
@_admin
def reject(conn, co, sid):
    """A draft the admin does not want. It stays in the history with its number."""
    d = _body()
    if _via(d) == 'claude':
        raise Bad('Only the admin can reject a string, on the ATS screen.', 403)
    _lock(conn)
    s = _string(conn, co, sid)
    if s['status'] != 'Draft':
        raise Bad('%s is already %s.' % (s['number'], s['status'].lower()), 409)
    conn.execute("UPDATE ra_strings SET status='Rejected' WHERE id=?", (sid,))
    _event(conn, sid, 'rejected', via=_via(d))
    conn.commit()
    return {'string': public(conn, co, [_string(conn, co, sid)])[0]}


@bp.route('/strings/<int:sid>/searched', methods=['POST'])
@_admin
def searched(conn, co, sid):
    d = _body()
    total = None
    if d.get('total_results') not in (None, ''):
        try:
            total = int(str(d['total_results']).replace(',', '').strip())
            assert total >= 0
        except (ValueError, AssertionError):
            raise Bad('total_results must be a number, as Naukri shows it.')
    _lock(conn)
    s = _string(conn, co, sid)
    if s['status'] in ('Draft', 'Rejected'):
        raise Bad('%s is not approved yet.' % s['number'], 409)
    conn.execute("UPDATE ra_strings SET status=CASE WHEN status='Approved' THEN 'Searched' ELSE status END, searched_by=?, searched_at=?, "
                 'total_results=COALESCE(?,total_results), active_at=?, active_seq=? WHERE id=?',
                 (int(real_user_id() or 0), ts(), total, ts(), _make_active(conn, co, s['mandate_id']), sid))
    _event(conn, sid, 'searched', '' if total is None else '%d results on Naukri' % total, _via(d))
    conn.commit()
    return {'string': public(conn, co, [_string(conn, co, sid)])[0]}


@bp.route('/mandate/<int:mid>', methods=['GET'])
@_admin
def for_mandate(conn, co, mid):
    """Search history of one mandate for the screen: active string, strings with results, latest screenings and their string."""
    if not conn.execute('SELECT 1 FROM mandates WHERE id=? AND owner_id=?', (mid, co)).fetchone():
        raise Bad('Mandate not found.', 404)
    limit, offset = 10, max(0, _int(request.args.get('offset')))
    rows = conn.execute('SELECT * FROM ra_strings WHERE company_id=? AND mandate_id=? ORDER BY id DESC LIMIT ? OFFSET ?',
                        (co, mid, limit, offset)).fetchall()
    a = active(conn, co, mid)
    return {'strings': public(conn, co, rows), 'active': a['number'] if a else '',
            'total': conn.execute('SELECT COUNT(*) FROM ra_strings WHERE company_id=? AND mandate_id=?', (co, mid)).fetchone()[0],
            'choices': [dict(r) for r in conn.execute("SELECT id, number FROM ra_strings WHERE company_id=? AND mandate_id=? AND status IN ('Approved','Searched','Screened') "
                                                      'ORDER BY id DESC LIMIT 200', (co, mid))],
            'analyses': _analyses(conn, co, 'mandate_id=?', [mid], 10),
            'families': [r['name'] for r in conn.execute('SELECT name FROM ra_families WHERE company_id=? ORDER BY name', (co,))],
            'loading': bool(ra_people.pending(conn, 1, co))}


@bp.route('/analyses/<int:gid>/link', methods=['POST'])
@_admin
def link(conn, co, gid):
    """Correct which search string a screening belongs to."""
    d = _body()
    if 'string_id' not in d:
        raise Bad('string_id is required (0 = not recorded).')
    sid = _int(d.get('string_id'))
    _lock(conn)
    r = conn.execute('SELECT mandate_id, string_id FROM ext_screen_runs WHERE company_id=? AND group_id=? ORDER BY id LIMIT 1', (co, gid)).fetchone()
    if not r:
        raise Bad('Screening not found.', 404)
    if sid:
        s = _string(conn, co, sid)
        if s['mandate_id'] != r['mandate_id']:
            raise Bad('%s belongs to another mandate.' % s['number'])
        if s['status'] in ('Draft', 'Rejected'):
            raise Bad('%s is not approved yet.' % s['number'], 409)
    was = r['string_id'] or 0
    if was != sid:
        conn.execute('UPDATE ext_screen_runs SET string_id=? WHERE company_id=? AND group_id=?', (sid, co, gid))
        conn.execute('UPDATE ra_sightings SET string_id=? WHERE company_id=? AND group_id=?', (sid, co, gid))
        if was:
            _event(conn, was, 'unlinked', 'Screening %d' % gid, _via(d))
            if not conn.execute('SELECT 1 FROM ext_screen_runs WHERE company_id=? AND mandate_id=? AND string_id=? LIMIT 1',
                                (co, r['mandate_id'], was)).fetchone():
                conn.execute("UPDATE ra_strings SET screened_at='', status=CASE WHEN searched_at<>'' THEN 'Searched' ELSE 'Approved' END "
                             "WHERE id=? AND status='Screened'", (was,))
        if sid:
            _event(conn, sid, 'linked', 'Screening %d' % gid, _via(d))
            mark_screened(conn, sid)
    conn.commit()
    return {'analysis_id': gid, 'string_id': sid}


@pages.route('/ra-ui.js')
def ra_ui_js():
    with open(os.path.join(ROOT, 'ra-ui.js'), encoding='utf-8') as fh:
        return Response(fh.read(), mimetype='application/javascript', headers={'Cache-Control': 'no-cache'})
