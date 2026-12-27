"""
Client limits (Memory Agent, Wave 1B): whom a client cannot hire from us.

  company   "Northwind Electric", current employees only, or current and former employees
  name      another name of the client itself; people who work there now are left out, like the client's own
  text      any other limit in words: shown in the Research Pack and the rule book, not checked by code

A limit counts only after the admin's yes: on the MA Desk, or as an answer to a
point that Claude suggested. The whole check is OFF until the admin has seen the
effect on made-up cards. While it is off, or the client has no limits, screening
and Matching Candidates work exactly as before. No AI call here.

"Works there" is read from the employer on the card, never from a brand among
the skills. If the card does not show a current employer, nobody is blocked:
the card gets the flag "check client limit".

Routes (company admins only)
  GET  /api/ma/limits               ?client=    limits, clients, on or off, the last comparison
  POST /api/ma/limits               from the screen: saved; from Claude: a point that waits for the admin's yes
  POST /api/ma/limits/<id>/remove   screen only
  POST /api/ma/limits/compare       made-up cards, before and after
  POST /api/ma/limits/switch        {"on": true}   screen only
"""

import json
import re

from flask import Blueprint, request

from modules import card_facts as cf, ma_points as mp, match_text as mt, register_migration
from modules.ra_notes import _name, company_key
from modules.ra_search import Bad, _admin, _body, _int, _lock, _via
from modules.shared import real_user_id, ts

bp = Blueprint('ma_limits', __name__, url_prefix='/api/ma')

KINDS = {'company': 'Company', 'name': 'Other name of the client', 'text': 'Other limit'}
SCOPES = {'current': 'current employees only', 'current_and_former': 'current and former employees'}
MAX_PER_CLIENT, SHOWN = 40, 5
_PERSONAL = re.compile(r'\b(fe)?males?\b|\b(wo)?m[ae]n\b|\blad(y|ies)\b|\bgender\b|\breligio|\bhindu|\bmuslim|\bchristian|\bsikh|\bcaste|\bage\b|\byears? old\b|\bmarried\b|\bpregnan', re.I)


@register_migration
def migrate(conn):
    for sql in (
        '''CREATE TABLE IF NOT EXISTS ma_client_limits (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, client TEXT NOT NULL, client_key TEXT NOT NULL,
            kind TEXT NOT NULL, value TEXT NOT NULL, value_key TEXT NOT NULL, scope TEXT DEFAULT '', status TEXT DEFAULT 'Approved',
            proof TEXT DEFAULT '{}', point_number INTEGER DEFAULT 0, approved_by INTEGER DEFAULT 0, approved_via TEXT DEFAULT '', created_at TEXT DEFAULT '',
            removed_by INTEGER DEFAULT 0, removed_at TEXT DEFAULT ''
        )''',
        'CREATE INDEX IF NOT EXISTS idx_ma_limits ON ma_client_limits(company_id, status, client_key)',
        '''CREATE TABLE IF NOT EXISTS ma_limit_switch (
            company_id INTEGER PRIMARY KEY, is_on INTEGER DEFAULT 0, compared_at TEXT DEFAULT '', comparison TEXT DEFAULT '', changed_by INTEGER DEFAULT 0, changed_at TEXT DEFAULT ''
        )''',
    ):
        conn.execute(sql)
    conn.commit()


# ══════════════════════════════════════════════════════════════════════════
#  Reading the limits of a client
# ══════════════════════════════════════════════════════════════════════════
def _rows(conn, co):
    return conn.execute("SELECT * FROM ma_client_limits WHERE company_id=? AND status='Approved' ORDER BY client_key, kind, id", (co,)).fetchall()


def for_client(conn, co, client):
    """Approved limits of this client, also when a job writes the client under one of its other names."""
    rows, keys = _rows(conn, co), {company_key(client)} - {''}
    if not keys:
        return []
    while True:
        more = {k for r in rows if r['kind'] == 'name' and (r['client_key'] in keys or r['value_key'] in keys) for k in (r['client_key'], r['value_key'])} - keys
        if not more:
            return [r for r in rows if r['client_key'] in keys]
        keys |= more


def is_on(conn, co):
    r = conn.execute('SELECT is_on FROM ma_limit_switch WHERE company_id=?', (co,)).fetchone()
    return bool(r and r['is_on'])


def _checks(rows):
    return [{'name': r['value'], 'scope': r['scope'] or 'current', 'own': r['kind'] == 'name'} for r in rows if r['kind'] != 'text']


def active(conn, co, client):
    """What screening and matching check for this client: [] while it is off. Never raises: they must work without it."""
    try:
        return _checks(for_client(conn, co, client)) if is_on(conn, co) else []
    except Exception as e:
        print('[ma-limits] not checked: %s: %s' % (type(e).__name__, e))
        return []


def line(r):
    return {'company': '%s: %s' % (r['value'], SCOPES.get(r['scope'], '')), 'name': '%s is the client itself: current employees only' % r['value']}.get(r['kind'], r['value'])


def lines(conn, co, client):
    """For the Research Pack and the rule book. Never raises."""
    try:
        return [line(r) for r in for_client(conn, co, client)]
    except Exception as e:
        print('[ma-limits] not shown: %s: %s' % (type(e).__name__, e))
        return []


def breakdown_warnings(conn, co, client, companies):
    """Target and acceptable companies of a Job Breakdown that break a limit. Nothing is changed there."""
    out, c = [], companies if isinstance(companies, dict) else {}
    for r in for_client(conn, co, client):
        if r['kind'] == 'text':
            continue
        for where, name in [('target', x) for x in c.get('target') or []] + [('acceptable', x) for x in c.get('ok') or []]:
            if mt.same_company(name, r['value']) or mt.same_company(r['value'], name):
                out.append('%s is a %s company, but the client does not take its %s.' % (name, where, 'current or former employees' if r['scope'] == 'current_and_former' else 'current employees')
                           + ('' if r['scope'] == 'current_and_former' else ' Former employees are fine, so it can stay on the list.'))
    return out


# ══════════════════════════════════════════════════════════════════════════
#  Checking a person
# ══════════════════════════════════════════════════════════════════════════
def _employer(l):
    """The part of a job line that names the employer: after "at", so that "Sales of ABB at Demo Traders" is Demo Traders."""
    parts = re.split(r'\bat\b|@', l, maxsplit=1, flags=re.I)
    return parts[-1]


def _earlier(text):
    ls, out = [l.strip() for l in str(text or '').split('\n') if l.strip()], []
    for i, l in enumerate(ls):
        if cf._PREVIOUS.match(l):
            rest = re.sub(r'^\W*(company|designation|role|employer)?\W*', '', cf._PREVIOUS.sub('', l), flags=re.I)
            rest = rest or (ls[i + 1] if i + 1 < len(ls) and not cf._LABEL.match(ls[i + 1]) else '')
            out.append(_employer(rest))
    return [x for x in out if x]


def _judge(limits, now, earlier, text):
    """{'client_limit', 'limit_check', 'limit_fine'}, only what applies. now: the current employer, '' when it is not shown."""
    out = {}
    for l in limits:
        what = 'the client (%s)' % l['name'] if l['own'] else l['name']
        before = any(mt.same_company(e, l['name']) for e in earlier)
        if now and mt.same_company(now, l['name']):
            return {'client_limit': 'Client limit: works at %s now' % what}
        if before and l['scope'] == 'current_and_former':
            return {'client_limit': 'Client limit: worked at %s earlier' % what}
        if before:
            out['limit_fine'] = l['name']
        elif mt.same_company(text, l['name']) and (l['scope'] == 'current_and_former' or not now):
            out['limit_check'] = l['name']
    return out


def on_card(limits, text):
    """One Naukri card."""
    if not limits:
        return {}
    past = cf.previous_only(text)
    cur = '' if past else re.sub(r'^Current:\s*', '', cf.current_line(text))
    out = _judge(limits, _employer(cur), _earlier(text), text)
    if past:                                                 # the job shown is an earlier one, so nothing is unknown about it
        out = {k: v for k, v in out.items() if k != 'limit_check' or any(l['scope'] == 'current_and_former' for l in limits)}
    return out


def on_profile(limits, company, text=''):
    """One ATS profile: the company field is the current employer; earlier employers are only in the text, so they get a flag."""
    return _judge(limits, str(company or '').strip(), _earlier(text), str(text or '')) if limits else {}


# ══════════════════════════════════════════════════════════════════════════
#  Saving a limit
# ══════════════════════════════════════════════════════════════════════════
def clients(conn, co):
    """Client names as the jobs write them, one per client."""
    out = {}
    for r in conn.execute("SELECT client, COUNT(*) AS n FROM mandates WHERE owner_id=? AND TRIM(COALESCE(client,''))<>'' AND COALESCE(status,'')<>'central' GROUP BY client ORDER BY n DESC", (co,)):
        out.setdefault(company_key(r['client']), r['client'].strip())
    out.pop(company_key(mp.POOL), None)
    return out


def read(conn, co, d):
    """The checked limit in d: {client, client_key, kind, value, value_key, scope}."""
    known = clients(conn, co)
    k = company_key(d.get('client') or '')
    if not k or k not in known:
        raise Bad('No job has the client "%s". The clients are: %s.' % (str(d.get('client') or '')[:60], ', '.join(sorted(known.values(), key=str.lower)[:40]) or 'none'))
    kind, scope = str(d.get('kind') or 'company').strip().lower(), str(d.get('scope') or '').strip().lower()
    if kind not in KINDS:
        raise Bad('kind must be company, name or text.')
    value = mp.clean(d.get('value'), 240 if kind == 'text' else 80)
    vk = mp._key(value) if kind == 'text' else company_key(value)
    if len(vk.replace(' ', '')) < 2:
        raise Bad('Write the company name.' if kind != 'text' else 'Write the limit.')
    if kind == 'text' and _PERSONAL.search(value):
        raise Bad('Gender, religion, caste, age and family are not used as a limit.')
    if kind == 'company' and scope not in SCOPES:
        raise Bad('scope must be current (current employees only) or current_and_former.')
    if kind == 'name' and vk == k:
        raise Bad('This is the name the client already has.')
    return {'client': known[k], 'client_key': k, 'kind': kind, 'value': value, 'value_key': vk, 'scope': scope if kind == 'company' else 'current' if kind == 'name' else ''}


def _live(conn, co, x):
    return conn.execute("SELECT * FROM ma_client_limits WHERE company_id=? AND status='Approved' AND client_key=? AND kind=? AND value_key=?", (co, x['client_key'], x['kind'], x['value_key'])).fetchone()


def shown(x):
    return {'company': '%s: %s' % (x['value'], SCOPES.get(x['scope'], '')), 'name': '%s is another name of the client' % x['value']}.get(x['kind'], x['value'])


def now(conn, co, x):
    """(what is saved now, True when that is already the same limit)."""
    r = _live(conn, co, x)
    return (shown(r) if r else 'no limit saved'), bool(r and r['scope'] == x['scope'])


def save(conn, co, x, proof, number=0, via='screen'):
    """Save an approved limit; the same company with another scope is replaced. The caller holds the lock and commits."""
    old = _live(conn, co, x)
    if old:
        _off(conn, old['id'])
    elif conn.execute("SELECT COUNT(*) FROM ma_client_limits WHERE company_id=? AND status='Approved' AND client_key=?", (co, x['client_key'])).fetchone()[0] >= MAX_PER_CLIENT:
        raise Bad('At most %d limits for one client.' % MAX_PER_CLIENT)
    i = conn.execute('INSERT INTO ma_client_limits (company_id, client, client_key, kind, value, value_key, scope, proof, point_number, approved_by, approved_via, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                     (co, x['client'], x['client_key'], x['kind'], x['value'], x['value_key'], x['scope'], json.dumps(proof, ensure_ascii=False), number, int(real_user_id() or 0), via, ts())).lastrowid
    return {'old': shown(old) if old else 'no limit saved', 'limit_id': i, 'replaced_id': old['id'] if old else 0}


def _off(conn, lid):
    conn.execute("UPDATE ma_client_limits SET status='Removed', removed_by=?, removed_at=? WHERE id=?", (int(real_user_id() or 0), ts(), lid))


def unsave(conn, co, res):
    """Undo of save(). False when it was changed since."""
    r = conn.execute("SELECT id FROM ma_client_limits WHERE id=? AND company_id=? AND status='Approved'", (res['limit_id'], co)).fetchone()
    if not r:
        return False
    _off(conn, r['id'])
    if res.get('replaced_id'):
        conn.execute("UPDATE ma_client_limits SET status='Approved', removed_by=0, removed_at='' WHERE id=? AND company_id=?", (res['replaced_id'], co))
    return True


# ══════════════════════════════════════════════════════════════════════════
#  Routes
# ══════════════════════════════════════════════════════════════════════════
def _switch(conn, co):
    return conn.execute('SELECT * FROM ma_limit_switch WHERE company_id=?', (co,)).fetchone()


def _ids(conn, co):
    return [r['id'] for r in _rows(conn, co) if r['kind'] != 'text']


def _compared(conn, co):
    """Has the admin seen the effect of the limits as they are now?"""
    s = _switch(conn, co)
    return bool(s) and mp._js(s['comparison'], {}).get('ids') == _ids(conn, co)


@bp.route('/limits', methods=['GET'])
@_admin
def limits(conn, co):
    """Client limits: companies a client cannot hire from, other names of the client, other limits; and if the check is on. ?client= for one client."""
    c = (request.args.get('client') or '').strip()
    rows, s = for_client(conn, co, c) if c else _rows(conn, co), _switch(conn, co)
    return {'on': is_on(conn, co), 'compared': _compared(conn, co), 'comparison': mp._js(s['comparison'] if s else '', {}).get('rows') or [], 'clients': sorted(clients(conn, co).values(), key=str.lower),
            'limits': [{'id': r['id'], 'client': r['client'], 'kind': r['kind'], 'value': r['value'], 'scope': r['scope'], 'text': line(r), 'proof': mp._js(r['proof'], {}),
                        'approved_by': _name(conn, r['approved_by']), 'approved_via': r['approved_via'], 'at': r['created_at']} for r in rows],
            'note': 'Limits written as text are only shown, not checked by code.'}


@bp.route('/limits', methods=['POST'])
@_admin
def add(conn, co):
    d = _body()
    via = _via(d)
    x = read(conn, co, d)
    if via != 'claude':
        _lock(conn)
        if now(conn, co, x)[1]:
            raise Bad('This limit is already saved.', 409)
        r = save(conn, co, x, {'source': 'admin', 'date': ts()[:10], 'quote': mp.clean(d.get('note'), 200)})
        conn.commit()
        return {'result': 'saved', 'id': r['limit_id'], 'replaced': r['old'] if r['replaced_id'] else ''}
    proof = mp._proof(d)
    _lock(conn)
    was, same = now(conn, co, x)
    if same:
        return {'result': 'already saved', 'saved': False}
    key = 'client_limit|%s' % '|'.join((x['client_key'], x['kind'], x['value_key'], x['scope']))
    r = mp.save_point(conn, co, via, 'client_limit', 'client_limit', key, set(), 0, x['client'], [], mp.clean(d.get('text'), 240) or 'Save this limit for %s?' % x['client'], was, shown(x), x, proof)
    conn.commit()
    return r


@bp.route('/limits/<int:lid>/remove', methods=['POST'])
@_admin
def remove(conn, co, lid):
    if _via(_body()) == 'claude':
        raise Bad('A limit is removed on the ATS screen only: MA Desk.', 403)
    _lock(conn)
    if not conn.execute("SELECT 1 FROM ma_client_limits WHERE id=? AND company_id=? AND status='Approved'", (lid, co)).fetchone():
        raise Bad('Not found.', 404)
    _off(conn, lid)
    conn.commit()
    return {'result': 'removed'}


def _made_up(rows):
    """The same good answer of the AI for every made-up card; only the employer differs. No AI call."""
    ai, lim = {'role_fit': 4, 'domain_fit': 4, 'core_fit': 3, 'reason': 'Fits the job'}, {'exp_min': 5, 'exp_max': 12, 'ctc_max': 15, 'locations': ['Pune']}
    head, out = 'Person %d\n8y 0m  ₹ 11 Lacs  Pune\n', []
    seen = [r for r in rows if r['kind'] != 'text'][:SHOWN]
    for r in seen:
        mine = _checks([x for x in rows if x['client_key'] == r['client_key']])
        for what, body in (('Works at %s now', 'Current\nArea Sales Manager at %s\nPrevious\nSales Engineer at Demo Traders'),
                           ('Worked at %s earlier', 'Current\nArea Sales Manager at Demo Traders\nPrevious\nSales Engineer at %s'),
                           ('Sells %s products, works elsewhere', 'Current\nArea Sales Manager at Demo Traders\nKey skills\n%s switchgear, sales'),
                           ('%s is named, current employer not shown', 'Key skills\n%s, sales')):
            text = head % (len(out) + 1) + body % r['value']
            f = cf.card_facts(text, lim, {'target': [r['value']]} if r['kind'] == 'company' else {})
            a, b = cf.combine(ai, dict(f), lim), cf.combine(ai, dict(f, **on_card(mine, text)), lim)
            out.append({'client': r['client'], 'limit': line(r), 'card': what % r['value'], 'before': [a['verdict'], a['score']], 'after': [b['verdict'], b['score']],
                        'why': b['reason'] if b['verdict'] != a['verdict'] else ', '.join(x for x in b['flags'] if x not in a['flags'])})
    return out


@bp.route('/limits/compare', methods=['POST'])
@_admin
def compare(conn, co):
    rows = _rows(conn, co)
    if not any(r['kind'] != 'text' for r in rows):
        raise Bad('First save a limit with a company.')
    out = _made_up(rows)
    conn.execute('INSERT INTO ma_limit_switch (company_id, compared_at, comparison) VALUES (?,?,?) ON CONFLICT(company_id) DO UPDATE SET compared_at=excluded.compared_at, comparison=excluded.comparison',
                 (co, ts(), json.dumps({'ids': _ids(conn, co), 'rows': out}, ensure_ascii=False)))
    conn.commit()
    return {'comparison': out}


@bp.route('/limits/switch', methods=['POST'])
@_admin
def switch(conn, co):
    d = _body()
    if _via(d) == 'claude':
        raise Bad('This is switched on the ATS screen only: MA Desk.', 403)
    on = d.get('on') is True
    if on and not _compared(conn, co):
        raise Bad('First look at the effect on made-up cards.', 409)
    conn.execute('INSERT INTO ma_limit_switch (company_id, is_on, changed_by, changed_at) VALUES (?,?,?,?) ON CONFLICT(company_id) DO UPDATE SET is_on=excluded.is_on, changed_by=excluded.changed_by, changed_at=excluded.changed_at',
                 (co, int(on), int(real_user_id() or 0), ts()))
    conn.commit()
    return {'on': on}
