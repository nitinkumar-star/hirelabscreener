"""
Research note and next action of a job (Research Agent, Wave 3A)

One research note per job. Every save is a new version and nothing is deleted.
  draft     waits for the admin
  approved  the note in use (one per job)
  replaced  an older version
  rejected
Only a company admin on the ATS screen can approve: there is no connector tool.

After approval the admin can send the note's companies to the Job Breakdown.
The screen shows every difference first, and only what the admin ticks changes.

The next action is a short status text ("waiting for ..."). It is not an
approval, so RA may write it. Every earlier text is kept.

Routes (company admins only)
  GET  /api/ra/mandate/<id>/note            the approved note, the draft, all versions
  POST /api/ra/mandate/<id>/note            save a draft; fields left out keep their text
  GET  /api/ra/notes/<id>                   one version
  POST /api/ra/notes/<id>/approve | /reject
  GET  /api/ra/notes/<id>/breakdown         what would change in the Job Breakdown
  POST /api/ra/notes/<id>/breakdown         {"base": "...", "changes": [{"name", "to"}]}
  POST /api/ra/mandate/<id>/next            {"text": "..."}
  GET  /api/ra/memory-notes                 old Memory notes tagged "ra", and what copying does
  POST /api/ra/memory-notes/copy            {"ids": [..]}  the originals stay
"""

import hashlib
import json
import re

from flask import Blueprint

from modules import job_profile as jp, match_text as mt, register_migration
from modules.ra_search import Bad, _admin, _body, _int, _lock, _via
from modules.shared import real_user_id, ts

bp = Blueprint('ra_notes', __name__, url_prefix='/api/ra')

TEXTS = {'understanding': 4000, 'worked': 3000, 'not_worked': 3000}
LISTS = {'titles': 60, 'keywords': 100}
GROUPS = ('target', 'ok', 'avoid', 'doubtful')                # 'ok' = acceptable, as in the Job Breakdown
MAX_COMPANIES, MAX_ANSWERS = 80, 40


@register_migration
def migrate(conn):
    for sql in (
        '''CREATE TABLE IF NOT EXISTS ra_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, mandate_id INTEGER NOT NULL,
            version INTEGER NOT NULL, status TEXT NOT NULL, body TEXT NOT NULL,
            created_by INTEGER DEFAULT 0, created_via TEXT DEFAULT '', created_at TEXT DEFAULT '',
            decided_by INTEGER DEFAULT 0, decided_at TEXT DEFAULT '', UNIQUE (company_id, mandate_id, version)
        )''',
        'CREATE INDEX IF NOT EXISTS idx_ra_notes_status ON ra_notes(company_id, status, mandate_id)',
        '''CREATE TABLE IF NOT EXISTS ra_breakdown_changes (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, mandate_id INTEGER NOT NULL, note_id INTEGER NOT NULL,
            before TEXT DEFAULT '', after TEXT DEFAULT '', user_id INTEGER DEFAULT 0, created_at TEXT DEFAULT ''
        )''',
        '''CREATE TABLE IF NOT EXISTS ra_next_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, mandate_id INTEGER NOT NULL,
            text TEXT DEFAULT '', user_id INTEGER DEFAULT 0, via TEXT DEFAULT '', memory_note_id INTEGER DEFAULT 0, created_at TEXT DEFAULT ''
        )''',
        'CREATE INDEX IF NOT EXISTS idx_ra_next ON ra_next_actions(company_id, mandate_id, created_at)',
        '''CREATE TRIGGER IF NOT EXISTS ra_notes_fixed BEFORE UPDATE OF body, version, mandate_id, company_id ON ra_notes
           BEGIN SELECT RAISE(ABORT, 'a saved research note cannot be changed'); END''',
        '''CREATE TRIGGER IF NOT EXISTS ra_notes_keep BEFORE DELETE ON ra_notes
           BEGIN SELECT RAISE(ABORT, 'research notes are never deleted'); END''',
    ):
        conn.execute(sql)
    conn.commit()


# ══════════════════════════════════════════════════════════════════════════
#  The note's content
# ══════════════════════════════════════════════════════════════════════════
def _long(name, v, n):
    v = str(v or '').strip()
    if len(v) > n:
        raise Bad('Not saved: "%s" is longer than %d characters.' % (name, n))       # never cut it silently
    return v


def company_key(name):
    return ' '.join(mt.company_words(name)) or str(name or '').strip().lower()


def clean(d, old=None):
    """The full note: the fields in d, the rest from the version before."""
    out = dict(old or {})
    for k, n in TEXTS.items():
        if k in d:
            out[k] = _long(k, d[k], n)
        out.setdefault(k, '')
    for k, n in LISTS.items():
        if k in d:
            raw = re.split(r'[\n,;]+', d[k]) if isinstance(d[k], str) else d[k]
            items = [' '.join(str(x or '').split()) for x in (raw if isinstance(raw, list) else [])]
            seen = {}
            for x in items:
                if x:
                    seen.setdefault(x.lower(), _long(k, x, 120))
            if len(seen) > n:
                raise Bad('Not saved: "%s" has %d items, the limit is %d.' % (k, len(seen), n))
            out[k] = list(seen.values())
        out.setdefault(k, [])
    if 'answers' in d:
        rows = [x for x in (d['answers'] if isinstance(d['answers'], list) else []) if isinstance(x, dict)]
        if len(rows) > MAX_ANSWERS:
            raise Bad('Not saved: more than %d answers.' % MAX_ANSWERS)
        out['answers'] = [{'question': _long('question', x.get('question'), 500), 'answer': _long('answer', x.get('answer'), 1500)}
                          for x in rows if str(x.get('question') or x.get('answer') or '').strip()]
    out.setdefault('answers', [])
    if 'companies' in d:
        raw = d['companies'] if isinstance(d['companies'], dict) else {}
        if 'acceptable' in raw and 'ok' not in raw:
            raw = dict(raw, ok=raw['acceptable'])
        # a group that is left out stays as it was
        groups, where = {g: [] for g in GROUPS}, {}
        for g in GROUPS:
            src = raw[g] if g in raw else (out.get('companies') or {}).get(g) or []
            for x in src if isinstance(src, list) else []:
                x = x if isinstance(x, dict) else {'name': x}
                name = _long('company', ' '.join(str(x.get('name') or '').split()), 60)
                if not name:
                    continue
                k = company_key(name)
                if k in where:
                    if where[k] != g:
                        raise Bad('Not saved: %s is in two company lists (%s and %s).' % (name, where[k], g))
                    continue
                where[k] = g
                groups[g].append({'name': name, 'proof': _long('proof', x.get('proof'), 500)})
            if len(groups[g]) > MAX_COMPANIES:
                raise Bad('Not saved: more than %d companies in "%s".' % (MAX_COMPANIES, g))
        out['companies'] = groups
    out.setdefault('companies', {g: [] for g in GROUPS})
    return out


def _filled(b):
    return any(b[k] for k in list(TEXTS) + list(LISTS) + ['answers']) or any(b['companies'].values())


# ══════════════════════════════════════════════════════════════════════════
#  Helpers
# ══════════════════════════════════════════════════════════════════════════
def job(conn, co, mid):
    m = conn.execute('SELECT id, role, client FROM mandates WHERE id=? AND owner_id=?', (mid, co)).fetchone()
    if not m:
        raise Bad('Mandate not found.', 404)
    return m


def _note(conn, co, nid):
    n = conn.execute('SELECT * FROM ra_notes WHERE id=? AND company_id=?', (nid, co)).fetchone()
    if not n:
        raise Bad('Research note not found.', 404)
    return n


def _name(conn, uid):
    x = conn.execute('SELECT display_name, username FROM users WHERE id=?', (uid,)).fetchone() if uid else None
    return (x['display_name'] or x['username']) if x else ''


def _public(conn, n, body=True):
    out = {'id': n['id'], 'version': n['version'], 'status': n['status'], 'by': _name(conn, n['created_by']), 'via': n['created_via'],
           'created_at': n['created_at'], 'decided_by': _name(conn, n['decided_by']), 'decided_at': n['decided_at']}
    if body:
        out['note'] = json.loads(n['body'])
    return out


def _screen_only(d):
    if _via(d) == 'claude':
        raise Bad('Only the admin can decide this, on the ATS screen.', 403)


def save_version(conn, co, mid, body, via):
    """The next version of the note, as the draft. Inside the caller's transaction."""
    v = (conn.execute('SELECT MAX(version) FROM ra_notes WHERE company_id=? AND mandate_id=?', (co, mid)).fetchone()[0] or 0) + 1
    conn.execute("UPDATE ra_notes SET status='replaced' WHERE company_id=? AND mandate_id=? AND status='draft'", (co, mid))
    return conn.execute("INSERT INTO ra_notes (company_id, mandate_id, version, status, body, created_by, created_via, created_at) VALUES (?,?,?,'draft',?,?,?,?)",
                        (co, mid, v, json.dumps(body, ensure_ascii=False), int(real_user_id() or 0), via, ts())).lastrowid


def next_action(conn, co, mid, n=1):
    rows = conn.execute('SELECT * FROM ra_next_actions WHERE company_id=? AND mandate_id=? ORDER BY created_at DESC, id DESC LIMIT ?', (co, mid, n)).fetchall()
    return [{'text': r['text'], 'by': _name(conn, r['user_id']), 'via': r['via'], 'at': r['created_at']} for r in rows]


# ══════════════════════════════════════════════════════════════════════════
#  Routes: the note
# ══════════════════════════════════════════════════════════════════════════
@bp.route('/mandate/<int:mid>/note', methods=['GET'])
@_admin
def read(conn, co, mid):
    """Research note of one mandate: the approved one, the waiting draft and the list of versions."""
    job(conn, co, mid)
    get = lambda st: conn.execute('SELECT * FROM ra_notes WHERE company_id=? AND mandate_id=? AND status=? ORDER BY version DESC LIMIT 1',
                                  (co, mid, st)).fetchone()
    a, d = get('approved'), get('draft')
    vs = conn.execute('SELECT * FROM ra_notes WHERE company_id=? AND mandate_id=? ORDER BY version DESC LIMIT 50', (co, mid)).fetchall()
    return {'approved': _public(conn, a) if a else None, 'draft': _public(conn, d) if d else None,
            'versions': [_public(conn, v, False) for v in vs]}


@bp.route('/mandate/<int:mid>/note', methods=['POST'])
@_admin
def save(conn, co, mid):
    job(conn, co, mid)
    d = _body()
    src = d.get('note') if isinstance(d.get('note'), dict) else d
    _lock(conn)
    last = conn.execute("SELECT * FROM ra_notes WHERE company_id=? AND mandate_id=? AND status IN ('draft','approved') ORDER BY version DESC LIMIT 1",
                        (co, mid)).fetchone()
    if d.get('based_on') is not None and _int(d.get('based_on')) != (last['version'] if last else 0):
        raise Bad('Not saved: there is a newer version of this note. Open it again first.', 409)
    old = json.loads(last['body']) if last else None
    body = clean(src, old)
    if not _filled(body):
        raise Bad('The note is empty.')
    if body == old:
        raise Bad('Nothing changed in the note.')
    nid = save_version(conn, co, mid, body, _via(d))
    conn.commit()
    return {'draft': _public(conn, _note(conn, co, nid)), 'kept_from_before': [k for k in body if k not in src and old and old.get(k)],
            'message': 'Saved as a draft. A company admin approves it in the ATS: RA tab of the job, or RA Desk.'}


@bp.route('/notes/<int:nid>', methods=['GET'])
@_admin
def one(conn, co, nid):
    """One version of a research note."""
    n = _note(conn, co, nid)
    return dict(_public(conn, n), mandate_id=n['mandate_id'])


@bp.route('/notes/<int:nid>/approve', methods=['POST'])
@_admin
def approve(conn, co, nid):
    _screen_only(_body())
    _lock(conn)
    n = _note(conn, co, nid)
    if n['status'] != 'draft':
        raise Bad('This version is not waiting for approval any more. Open the note again.', 409)
    conn.execute("UPDATE ra_notes SET status='replaced' WHERE company_id=? AND mandate_id=? AND status='approved'", (co, n['mandate_id']))
    conn.execute("UPDATE ra_notes SET status='approved', decided_by=?, decided_at=? WHERE id=?", (int(real_user_id() or 0), ts(), nid))
    from modules.ra_coverage import add_from_note
    added = add_from_note(conn, co, n['mandate_id'], json.loads(n['body']))
    conn.commit()
    return {'note': _public(conn, _note(conn, co, nid)), 'added_to_coverage': added}


@bp.route('/notes/<int:nid>/reject', methods=['POST'])
@_admin
def reject(conn, co, nid):
    _screen_only(_body())
    _lock(conn)
    if _note(conn, co, nid)['status'] != 'draft':
        raise Bad('This version is not waiting for approval any more. Open the note again.', 409)
    conn.execute("UPDATE ra_notes SET status='rejected', decided_by=?, decided_at=? WHERE id=?", (int(real_user_id() or 0), ts(), nid))
    conn.commit()
    return {}


# ══════════════════════════════════════════════════════════════════════════
#  The note's companies -> Job Breakdown
# ══════════════════════════════════════════════════════════════════════════
def _breakdown(conn, mid):
    r = jp._row(conn, mid)
    try:
        prof = json.loads(r['profile'] or '{}') if r else {}
    except ValueError:
        prof = {}
    if not prof.get('core') and not prof.get('important') and not prof.get('nice'):
        raise Bad('This job has no Job Breakdown yet. Create it first in the Job Breakdown tab.', 409)
    return r, prof


def _diff(prof, note):
    """Every difference between the companies of the breakdown and of the note."""
    have = {company_key(c): (c, g) for g in ('target', 'ok', 'avoid') for c in (prof.get('companies') or {}).get(g) or []}
    want = {company_key(c['name']): (c, g) for g in ('target', 'ok', 'avoid') for c in note['companies'][g]}
    out = [{'name': have[k][0] if k in have else c['name'], 'from': have[k][1] if k in have else '', 'to': g, 'proof': c['proof'],
            'kind': 'move' if k in have else 'add'} for k, (c, g) in want.items() if k not in have or have[k][1] != g]
    out += [{'name': n, 'from': g, 'to': '', 'proof': '', 'kind': 'remove'} for k, (n, g) in have.items() if k not in want]
    return out, sum(1 for k in want if k in have and have[k][1] == want[k][1])


def _base(prof):
    return hashlib.sha1(json.dumps(prof.get('companies') or {}, sort_keys=True).encode()).hexdigest()


def _approved(conn, co, nid):
    n = _note(conn, co, nid)
    if n['status'] != 'approved':
        raise Bad('Approve the research note first.', 409)
    return n


@bp.route('/notes/<int:nid>/breakdown', methods=['GET'])
@_admin
def compare(conn, co, nid):
    """Companies of an approved research note against the Job Breakdown: what would be added, moved or removed."""
    n = _approved(conn, co, nid)
    r, prof = _breakdown(conn, n['mandate_id'])
    ch, same = _diff(prof, json.loads(n['body']))
    return {'changes': ch, 'same': same, 'base': _base(prof), 'edited': r['status'] == 'edited',
            'edited_by': _name(conn, r['edited_by']), 'edited_at': r['edited_at']}


@bp.route('/notes/<int:nid>/breakdown', methods=['POST'])
@_admin
def send(conn, co, nid):
    d = _body()
    _screen_only(d)
    _lock(conn)
    n = _approved(conn, co, nid)
    r, prof = _breakdown(conn, n['mandate_id'])
    if d.get('base') != _base(prof):
        raise Bad('Not saved: the Job Breakdown was changed meanwhile. Look at the differences again.', 409)
    ch, _same = _diff(prof, json.loads(n['body']))
    picked = {(str(x.get('name')), str(x.get('to') or '')) for x in d.get('changes') or [] if isinstance(x, dict)}
    todo = [c for c in ch if (c['name'], c['to']) in picked]
    if not todo or len(todo) != len(picked):
        raise Bad('Choose at least one of the differences shown.')
    before = prof.get('companies') or {}
    after = {g: list(before.get(g) or []) for g in ('target', 'ok', 'avoid')}
    for c in todo:
        if c['from']:
            after[c['from']].remove(c['name'])
        if c['to']:
            after[c['to']].append(c['name'])
    big = [g for g in after if len(after[g]) > jp.LIMITS['companies']]
    if big:
        raise Bad('Not saved: a company list in the Job Breakdown can have %d names. Choose fewer.' % jp.LIMITS['companies'], 409)
    prof['companies'] = after
    conn.execute('INSERT INTO ra_breakdown_changes (company_id, mandate_id, note_id, before, after, user_id, created_at) VALUES (?,?,?,?,?,?,?)',
                 (co, n['mandate_id'], nid, json.dumps(before, ensure_ascii=False), json.dumps(after, ensure_ascii=False), int(real_user_id() or 0), ts()))
    jp._save(conn, n['mandate_id'], prof, r['source_hash'], 'edited')        # keeps the "JD changed" mark; commits
    return {'changed': len(todo)}


# ══════════════════════════════════════════════════════════════════════════
#  Next action, and the old notes in Memory
# ══════════════════════════════════════════════════════════════════════════
@bp.route('/mandate/<int:mid>/next', methods=['POST'])
@_admin
def set_next(conn, co, mid):
    job(conn, co, mid)
    d = _body()
    text = _long('next action', d.get('text'), 3000)
    _lock(conn)
    conn.execute('INSERT INTO ra_next_actions (company_id, mandate_id, text, user_id, via, created_at) VALUES (?,?,?,?,?,?)',
                 (co, mid, text, int(real_user_id() or 0), _via(d), ts()))
    conn.commit()
    return {'next_action': next_action(conn, co, mid)[0]}


def _memory(conn, co):
    try:
        rows = conn.execute("SELECT * FROM memory_notes WHERE company_id=? AND tags LIKE '%ra%' ORDER BY id", (co,)).fetchall()
    except Exception as e:
        print('[ra-notes] Memory not read: %s' % e)
        return []
    out = []
    done = {r[0] for r in conn.execute('SELECT memory_note_id FROM ra_next_actions WHERE company_id=? AND memory_note_id>0', (co,))}
    for r in rows:
        try:
            tags = [str(t).strip().lower() for t in json.loads(r['tags'] or '[]')]
        except ValueError:
            continue
        if 'ra' not in tags or r['id'] in done or r['status'] != 'active':
            continue
        m = conn.execute('SELECT role, client FROM mandates WHERE id=? AND owner_id=?', (r['entity_id'], co)).fetchone() if r['scope'] == 'mandate' and r['entity_id'] else None
        out.append({'id': r['id'], 'title': r['title'], 'text': r['content'], 'saved_at': r['updated_at'] or r['created_at'], 'user_id': r['created_by'],
                    'mandate_id': r['entity_id'] if m else 0, 'job': '%s, %s' % (m['role'], m['client']) if m else '',
                    'can_copy': bool(m), 'why_not': '' if m else 'This note is not linked to a job.'})
    return out


@bp.route('/memory-notes', methods=['GET'])
@_admin
def memory_notes(conn, co):
    """Old Research Agent notes in Memory (tag "ra") that are not copied to the RA tab yet."""
    return {'notes': [{k: v for k, v in n.items() if k != 'user_id'} for n in _memory(conn, co)]}


@bp.route('/memory-notes/copy', methods=['POST'])
@_admin
def copy_memory(conn, co):
    d = _body()
    _screen_only(d)
    ids = {_int(x) for x in d.get('ids') or []}
    _lock(conn)
    rows = [n for n in _memory(conn, co) if n['id'] in ids and n['can_copy']]
    for n in rows:                             # with the date of the note, so it never covers a newer next action
        conn.execute('INSERT INTO ra_next_actions (company_id, mandate_id, text, user_id, via, memory_note_id, created_at) VALUES (?,?,?,?,?,?,?)',
                     (co, n['mandate_id'], n['text'], n['user_id'], 'memory', n['id'], n['saved_at']))
    conn.commit()
    return {'copied': len(rows)}
