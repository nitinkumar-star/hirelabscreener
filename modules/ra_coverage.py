"""
Coverage sheet of a family (Research Agent, Wave 3A)

What could be searched for a family such as LV Sales: companies, titles,
products and brands, cities, past employers and wide searches.

An item is TRIED only when a search string that was run on Naukri belongs to it:
  - the name stands in the string (never when it is excluded with NOT), or
  - someone linked the string to the item.
Nobody can tick an item without such a string. The sheet never says that a
market is finished: it is a list of what we thought of, not of the market.

Routes (company admins only)
  GET  /api/ra/coverage        ?family= | ?mandate_id=   (&kind= &open=1 &limit= &offset=)
  POST /api/ra/coverage        {"family" | "mandate_id", "items": [{"kind", "name", "note", "string"}]}
  PUT  /api/ra/coverage/<id>   {"note": "...", "hidden": true | false, "unlink": <string id>}
"""

import re

from flask import Blueprint, request

from modules import match_text as mt, register_migration
from modules.ra_notes import company_key, job
from modules.ra_search import RUN, Bad, _admin, _body, _family, _int, _lock, _via
from modules.shared import real_user_id, ts

bp = Blueprint('ra_coverage', __name__, url_prefix='/api/ra')

KINDS = {'company': 'Companies', 'title': 'Titles', 'product': 'Products and brands', 'city': 'Cities',
         'past_employer': 'Past employers', 'wide': 'Wide searches'}
MAX_ITEMS = 1500


@register_migration
def migrate(conn):
    for sql in (
        '''CREATE TABLE IF NOT EXISTS ra_coverage (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, family_id INTEGER NOT NULL,
            kind TEXT NOT NULL, name TEXT NOT NULL, name_key TEXT NOT NULL, note TEXT DEFAULT '', hidden INTEGER DEFAULT 0,
            created_by INTEGER DEFAULT 0, created_via TEXT DEFAULT '', created_at TEXT DEFAULT '',
            UNIQUE (company_id, family_id, kind, name_key)
        )''',
        '''CREATE TABLE IF NOT EXISTS ra_coverage_links (
            coverage_id INTEGER NOT NULL, string_id INTEGER NOT NULL, company_id INTEGER NOT NULL,
            user_id INTEGER DEFAULT 0, via TEXT DEFAULT '', created_at TEXT DEFAULT '', PRIMARY KEY (coverage_id, string_id)
        )''',
    ):
        conn.execute(sql)
    conn.commit()


# ══════════════════════════════════════════════════════════════════════════
#  What a search string really searches
# ══════════════════════════════════════════════════════════════════════════
def terms(text):
    """The phrases of a Boolean string, without everything behind NOT.
    '("LV sales" OR MCCB) NOT (cables OR "wire sales")' -> ['LV sales', 'MCCB']"""
    toks = re.findall(r'"[^"]*"|[()]|[^\s()"]+', re.sub('[\u201c\u201d\u201e]', '"', str(text or '')))
    out, cur, i = [], [], 0

    def end():
        if cur:
            out.append(' '.join(cur))
            cur.clear()
    while i < len(toks):
        t = toks[i]
        if t.upper() == 'NOT' or (t.startswith('-') and len(t) > 1) or t == '-':
            end()
            if t.upper() == 'NOT' or t == '-':
                i += 1                                    # skip the word, phrase or bracket that follows
            depth = 0
            while i < len(toks):
                depth += {'(': 1, ')': -1}.get(toks[i], 0)
                i += 1
                if depth <= 0:
                    break
            continue
        if t in '()' or t.upper() in ('AND', 'OR'):
            end()
        elif t.startswith('"'):
            end()
            if t.strip('" '):
                out.append(t.strip('" '))
        else:
            if t.strip(','):
                cur.append(t.strip(','))
            if t.endswith(','):
                end()
        i += 1
    end()
    return out


def _places(filters):
    out = set()
    for line in re.split(r'[\n,;]+', str(filters or '')):
        if re.search(r'\b(not|exclud\w*|except|without)\b', line, re.I):
            continue
        for p in mt.split_places(line.split(':')[-1]):
            if not re.search(r'\d', p):
                out.add(mt.city(p))
    return out - {''}


class _Search:
    """One string, prepared for many comparisons."""

    def __init__(self, s):
        self.id, self.number, self.run = s['id'], s['number'], s['status'] in RUN
        ts_ = terms(s['text'])
        self.words = {tuple(mt.words(t)) for t in ts_}
        self.first = {}
        for t in ts_:
            w = mt.company_words(t)
            if w:
                self.first.setdefault(w[0], []).append(t)
        self.cities = {mt.city(t) for t in ts_} | _places(s['filters'])

    def has(self, kind, name):
        if kind == 'company':
            w = mt.company_words(name)
            return bool(w) and any(mt.same_company(t, name) for t in self.first.get(w[0], ()))
        if kind == 'city':
            return mt.city(name) in self.cities
        if kind in ('title', 'product'):
            w = tuple(mt.words(name))
            # "area sales manager" is found by the phrase "sales manager", not the other way round
            return w in self.words or any(len(t) > 1 and any(w[i:i + len(t)] == t for i in range(len(w) - len(t) + 1)) for t in self.words)
        return False                                      # past employers and wide searches are linked by hand


def sheet(conn, co, fid, kind=''):
    """All items of a family with the strings that belong to them."""
    q = 'SELECT * FROM ra_coverage WHERE company_id=? AND family_id=? AND hidden=0' + (' AND kind=?' if kind else '') + ' ORDER BY name_key'
    items = conn.execute(q, [co, fid] + ([kind] if kind else [])).fetchall()
    ss = {s['id']: _Search(s) for s in conn.execute('SELECT id, number, status, text, filters FROM ra_strings WHERE company_id=? AND family_id=? ORDER BY id', (co, fid))}
    links = {}
    for r in conn.execute('SELECT l.coverage_id, l.string_id FROM ra_coverage_links l JOIN ra_coverage c ON c.id=l.coverage_id '
                          'WHERE c.company_id=? AND c.family_id=?', (co, fid)):
        links.setdefault(r['coverage_id'], set()).add(r['string_id'])
    out = []
    for i in items:
        hit = [(s, s.id in links.get(i['id'], ())) for s in ss.values() if s.id in links.get(i['id'], ()) or s.has(i['kind'], i['name'])]
        out.append({'id': i['id'], 'kind': i['kind'], 'name': i['name'], 'note': i['note'], 'tried': any(s.run for s, _l in hit),
                    'strings': [{'id': s.id, 'number': s.number, 'run': s.run, 'linked': l} for s, l in hit]})
    return out


def summary(items):
    return {k: {'label': v, 'listed': sum(1 for i in items if i['kind'] == k), 'tried': sum(1 for i in items if i['kind'] == k and i['tried'])}
            for k, v in KINDS.items()}


# ══════════════════════════════════════════════════════════════════════════
#  Adding
# ══════════════════════════════════════════════════════════════════════════
def _key(kind, name):
    if kind in ('company', 'past_employer'):
        return company_key(name)
    return mt.city(name) if kind == 'city' else ' '.join(mt.words(name))


def _add(conn, co, fid, kind, name, note='', via=''):
    """(id, is it new)"""
    k = _key(kind, name) or name.lower()
    r = conn.execute('SELECT id, hidden FROM ra_coverage WHERE company_id=? AND family_id=? AND kind=? AND name_key=?', (co, fid, kind, k)).fetchone()
    if r and r['hidden'] and via != 'note':              # added again by hand after it was removed
        conn.execute('UPDATE ra_coverage SET hidden=0 WHERE id=?', (r['id'],))
        return r['id'], True
    if r:
        return r['id'], False
    return conn.execute('INSERT INTO ra_coverage (company_id, family_id, kind, name, name_key, note, created_by, created_via, created_at) VALUES (?,?,?,?,?,?,?,?,?)',
                        (co, fid, kind, name, k, note, int(real_user_id() or 0), via, ts())).lastrowid, True


def add_from_note(conn, co, mid, note):
    """An approved research note puts its companies and titles on the family's sheet. Inside the caller's transaction."""
    f = conn.execute('SELECT family_id FROM ra_job_family WHERE mandate_id=? AND company_id=?', (mid, co)).fetchone()
    if not f:
        return 0
    todo = [('company', c['name']) for g in ('target', 'ok') for c in note['companies'][g]] + [('title', t) for t in note['titles']]
    room = MAX_ITEMS - conn.execute('SELECT COUNT(*) FROM ra_coverage WHERE company_id=? AND family_id=?', (co, f['family_id'])).fetchone()[0]
    return sum(_add(conn, co, f['family_id'], k, n, via='note')[1] for k, n in todo[:max(0, room)])


def find_family(conn, co, name='', mid=0, create=False):
    if name:
        if create:
            return _family(conn, co, name)
        f = conn.execute('SELECT * FROM ra_families WHERE company_id=? AND (id=? OR code=? OR name_key=?)',
                         (co, _int(name) if str(name).isdigit() else 0, str(name).strip().upper(), ' '.join(re.findall(r'[a-z0-9]+', str(name).lower())))).fetchone()
        if not f:
            raise Bad('Family not found.', 404)
        return f
    job(conn, co, mid)
    f = conn.execute('SELECT f.* FROM ra_job_family j JOIN ra_families f ON f.id=j.family_id AND f.company_id=j.company_id WHERE j.mandate_id=? AND j.company_id=?',
                     (mid, co)).fetchone()
    if not f:
        raise Bad('This job has no family yet. Choose it in the RA tab, Screening rules.', 409)
    return f


@bp.route('/coverage', methods=['GET'])
@_admin
def read(conn, co):
    """Coverage sheet of a family (or of a mandate's family): what was tried on Naukri and what was not."""
    a = request.args
    f = find_family(conn, co, a.get('family'), _int(a.get('mandate_id')))
    every = sheet(conn, co, f['id'])
    items = [i for i in every if (not a.get('kind') or i['kind'] == a['kind']) and (a.get('open') != '1' or not i['tried'])]
    limit, offset = max(1, min(_int(a.get('limit')) or 50, 200)), max(0, _int(a.get('offset')))
    return {'family': f['name'], 'family_id': f['id'], 'summary': summary(every), 'items': items[offset:offset + limit], 'total': len(items),
            'next_offset': offset + limit if offset + limit < len(items) else None,
            'strings': [dict(r) for r in conn.execute("SELECT id, number FROM ra_strings WHERE company_id=? AND family_id=? AND status IN ('Searched','Screened') "
                                                      'ORDER BY id DESC LIMIT 200', (co, f['id']))],
            'note': 'Tried means that a string which was run on Naukri belongs to the item. This is the list we thought of, not the whole market.'}


@bp.route('/coverage', methods=['POST'])
@_admin
def write(conn, co):
    d = _body()
    rows = d.get('items')
    if not isinstance(rows, list) or not rows:
        raise Bad('items is required: a list of {kind, name}.')
    if len(rows) > 200:
        raise Bad('At most 200 items at a time.')
    _lock(conn)
    f = find_family(conn, co, d.get('family'), _int(d.get('mandate_id')), create=True)
    n = conn.execute('SELECT COUNT(*) FROM ra_coverage WHERE company_id=? AND family_id=?', (co, f['id'])).fetchone()[0]
    added, there, linked, refused = 0, 0, 0, []
    for x in rows:
        x = x if isinstance(x, dict) else {}
        kind, name, why, s = str(x.get('kind') or '').strip().lower(), ' '.join(str(x.get('name') or '').split()), '', None
        if kind not in KINDS:
            why = 'kind must be one of: ' + ', '.join(KINDS)
        elif not 2 <= len(name) <= 120 or len(str(x.get('note') or '')) > 500:
            why = 'the name needs 2 to 120 characters and the note at most 500'
        elif x.get('string'):
            s = conn.execute('SELECT id, status, family_id FROM ra_strings WHERE company_id=? AND (number=? OR id=?)',
                             (co, str(x['string']).strip().upper(), _int(x['string']))).fetchone()
            why = 'search string not found' if not s else 'the string belongs to another family' if s['family_id'] != f['id'] \
                else 'the string was not run on Naukri yet' if s['status'] not in RUN else ''
        elif x.get('tried'):
            why = 'only a search string that was run on Naukri can mark it as tried: give "string"'
        if not why and n + added >= MAX_ITEMS:
            why = 'the sheet is full (%d items)' % MAX_ITEMS
        if why:
            refused.append({'name': name, 'why': why})
            continue
        cid, new = _add(conn, co, f['id'], kind, name, str(x.get('note') or '').strip(), _via(d))
        added, there = added + new, there + (not new)
        if s:
            linked += conn.execute('INSERT OR IGNORE INTO ra_coverage_links (coverage_id, string_id, company_id, user_id, via, created_at) VALUES (?,?,?,?,?,?)',
                                   (cid, s['id'], co, int(real_user_id() or 0), _via(d), ts())).rowcount
    conn.commit()
    return {'family': f['name'], 'added': added, 'already_there': there, 'linked': linked, 'refused': refused}


@bp.route('/coverage/<int:cid>', methods=['PUT'])
@_admin
def change(conn, co, cid):
    d = _body()
    _lock(conn)
    if not conn.execute('SELECT 1 FROM ra_coverage WHERE id=? AND company_id=?', (cid, co)).fetchone():
        raise Bad('Item not found.', 404)
    if 'note' in d:
        if len(str(d['note'] or '')) > 500:
            raise Bad('The note can have at most 500 characters.')
        conn.execute('UPDATE ra_coverage SET note=? WHERE id=?', (str(d['note'] or '').strip(), cid))
    if 'hidden' in d:
        conn.execute('UPDATE ra_coverage SET hidden=? WHERE id=?', (1 if d['hidden'] is True else 0, cid))
    if d.get('unlink'):
        conn.execute('DELETE FROM ra_coverage_links WHERE coverage_id=? AND string_id=? AND company_id=?', (cid, _int(d['unlink']), co))
    conn.commit()
    return {}
