"""
Memory Agent: money after joining (MA, Wave 2B). Company admins only. No AI call here.

  people who joined and have no invoice      finance.not_invoiced
  invoices due soon and overdue              finance.load_invoices
  the end of the guarantee period            candidates.guarantee_days, or the terms of the client
  the terms of each client                   payment days stay in finance_client (one place for finance
                                             and for this page); guarantee days and the day of the
                                             invoice are in ma_client_terms

If a client has no terms saved, the row says so and shows the general setting as
an assumption. This module never creates, changes or sends an invoice.

Two tasks for the admin, only while the joining calls are ON (sync(), run by the
reminder loop through ma_joining.tick):
  "Make the invoice"       for a person who moved to Joined after Start; closed when the invoice exists
  "Guarantee ends"         15 days before the end

Routes
  GET  /api/ma/money                 ?view=now|invoice|payments|guarantee|terms &offset=
  POST /api/ma/money/terms           {"client", "payment_days", "guarantee_days", "invoice_after_days"}  screen only
  POST /api/ma/money/people/<cid>    {"no_invoice": true}                                                screen only
"""

import datetime
import json

from flask import Blueprint, request

from modules import finance as F, ma_joining as J, ma_points as mp, register_migration
from modules.ra_search import Bad, _admin, _body, _int, _lock, _via
from modules.shared import real_user_id, ts

bp = Blueprint('ma_money', __name__, url_prefix='/api/ma/money')

PAGE, NOW, SOON, WARN = 25, 10, 7, 15                       # SOON: invoice due in days; WARN: days before the guarantee ends
GUARANTEE = 90                                              # the default of candidates.guarantee_days
LIMITS = {'payment_days': (1, 180, 'Payment days'), 'guarantee_days': (1, 365, 'Guarantee days'), 'invoice_after_days': (0, 180, 'Invoice after joining')}


@register_migration
def migrate(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS ma_client_terms (
        company_id INTEGER NOT NULL, client_key TEXT NOT NULL, client TEXT DEFAULT '', guarantee_days INTEGER, invoice_after_days INTEGER,
        updated_by INTEGER DEFAULT 0, updated_at TEXT DEFAULT '', PRIMARY KEY (company_id, client_key))''')
    conn.execute('''CREATE TABLE IF NOT EXISTS ma_money_people (
        company_id INTEGER NOT NULL, candidate_id INTEGER NOT NULL, no_invoice INTEGER DEFAULT 0,
        invoice_asked INTEGER DEFAULT 0, guarantee_asked TEXT DEFAULT '', updated_at TEXT DEFAULT '', PRIMARY KEY (company_id, candidate_id))''')
    conn.commit()


# ══════════════════════════════════════════════════════════════════════════
#  Reading
# ══════════════════════════════════════════════════════════════════════════
def _settings(conn, co):
    """The finance settings, without the first-use write of finance.get_settings (it starts the freelancer commissions)."""
    s, r = dict(F.DEFAULTS), conn.execute('SELECT * FROM finance_settings WHERE company_id=?', (co,)).fetchone()
    s.update({k: r[k] for k in s if r and k in r.keys() and r[k] is not None})
    return s


class Terms:
    def __init__(self, conn, co, s):
        self.pay = {k: r['payment_days'] for k, r in F.client_rules(conn, co).items() if r['payment_days']}
        self.own = {r['client_key']: r for r in conn.execute('SELECT * FROM ma_client_terms WHERE company_id=?', (co,))}
        self.general = {'payment_days': int(s['default_payment_days']), 'guarantee_days': GUARANTEE, 'invoice_after_days': 0}

    def saved(self, client):
        k = F.ckey(client)
        o = self.own.get(k)
        return {'payment_days': self.pay.get(k), 'guarantee_days': o['guarantee_days'] if o else None, 'invoice_after_days': o['invoice_after_days'] if o else None}

    def get(self, client, what):
        """(days, note). The note is empty when the days are saved for this client."""
        v = self.saved(client)[what]
        if v is not None:
            return v, ''
        g = self.general[what]
        return g, 'terms not saved, assumed: ' + {'payment_days': 'payment in %d days' % g, 'guarantee_days': 'guarantee of %d days' % g, 'invoice_after_days': 'invoice on the joining day'}[what]


def _iso(v):
    d = F.pdate(v)
    return d.isoformat() if d else ''


def _plus(days, day):
    return (datetime.date.fromisoformat(day) + datetime.timedelta(days=int(days))).isoformat()


def _between(a, b):
    return (datetime.date.fromisoformat(b) - datetime.date.fromisoformat(a)).days


def _joined(conn, co):
    return [r for r in conn.execute("SELECT c.id, c.name, c.stage, c.mandate_id, c.joining_date, c.guarantee_days, c.created_at, m.role, m.client FROM candidates c "
                                    "LEFT JOIN mandates m ON m.id=c.mandate_id AND m.owner_id=c.owner_id WHERE c.owner_id=? AND LOWER(c.stage) LIKE '%joined%'", (co,)).fetchall() if J._state(r['stage']) == 'joined']


def _guarantee_end(c, terms):
    """(date, note). Days changed by hand on the person come first; 90 there is only the default."""
    jd, own = _iso(c['joining_date']), F._int(c['guarantee_days'])
    if not jd:
        return '', ''
    days, note = (own, '') if own > 0 and own != GUARANTEE else terms.get(c['client'], 'guarantee_days')
    return _plus(days, jd), note


def _left(conn, co):
    """People who, by the last call after joining, do not work there any more."""
    out = {}
    for r in conn.execute("SELECT j.candidate_id, k.still_there FROM ma_joining_calls k JOIN ma_joinings j ON j.id=k.joining_id AND j.status='joined' "
                          "WHERE k.company_id=? AND k.status='done' AND k.still_there<>'' ORDER BY k.done_at, k.id", (co,)):
        out[r['candidate_id']] = r['still_there'] == 'no'
    return {c for c, gone in out.items() if gone}


def _to_invoice(conn, co, invoices, s, terms, today):
    """Joined and no invoice; and people whose joining day has passed but whose stage is not Joined yet."""
    skip = {r[0] for r in conn.execute('SELECT candidate_id FROM ma_money_people WHERE company_id=? AND no_invoice=1', (co,))}
    rows = []
    for r in F.not_invoiced(conn, co, invoices, s):
        state, jd = J._state(r['stage']), _iso(r['joining_date'])
        if r['candidate_id'] in skip or state == 'stopped' or (state == 'active' and (not jd or jd > today)):
            continue
        after, note = terms.get(r['client'], 'invoice_after_days')
        x = {'candidate_id': r['candidate_id'], 'name': r['name'], 'job': mp._job_name(r), 'client': r['client'], 'joining_date': jd or 'not saved',
             'invoice_on': _plus(after, jd) if jd else '', 'expected_fee': r['expected_fee']}
        if note:
            x['terms'] = note
        if state == 'active':
            x['check'] = 'The joining day has passed, but the stage is %s. Did they join?' % r['stage']
        rows.append(x)
    return sorted(rows, key=lambda x: (x['invoice_on'], x['candidate_id']), reverse=True)


def _payments(conn, co, invoices, terms, today):
    """Unpaid invoices that are overdue or due within SOON days."""
    written = {r[0] for r in conn.execute("SELECT id FROM invoices WHERE owner_id=? AND COALESCE(due_date,'')<>''", (co,)) }
    out = []
    for i in F.aging(invoices, datetime.date.fromisoformat(today))['invoices']:
        if not i['due_date'] or i['due_date'] > _plus(SOON, today):
            continue
        x = {'invoice_id': i['id'], 'invoice': i['no'], 'client': i['client'], 'amount': i['amount'], 'due_date': i['due_date'], 'overdue_days': i['overdue_days'],
             'status': 'overdue' if i['overdue_days'] else 'due soon', 'last_reminder': (i['last_reminder_at'] or '')[:10]}
        note = '' if i['id'] in written else terms.get(i['client'], 'payment_days')[1]
        if note:
            x['terms'] = note
        out.append(x)
    return sorted(out, key=lambda x: (x['due_date'], x['invoice_id']))


def _guarantees(conn, co, terms, today):
    gone, out = _left(conn, co), []
    for c in _joined(conn, co):
        end, note = _guarantee_end(c, terms)
        if not end or end < today:
            continue
        x = {'candidate_id': c['id'], 'name': c['name'] or '', 'job': mp._job_name(c), 'client': c['client'] or '', 'joining_date': _iso(c['joining_date']), 'guarantee_ends': end, 'days_left': _between(today, end)}
        if note:
            x['terms'] = note
        if c['id'] in gone:
            x['left'] = 'The person does not work there any more, inside the guarantee period.'
        out.append(x)
    return sorted(out, key=lambda x: ('left' not in x, x['guarantee_ends'], x['candidate_id']))


def _load(conn, co):
    s = _settings(conn, co)
    return s, F.load_invoices(conn, co, s), Terms(conn, co, s)


def _needs(g):
    return 'left' in g or g['days_left'] <= WARN


def for_today(conn, co):
    """Short rows for the daily read, the most urgent first. Never raises: the daily read must work without it."""
    try:
        today = ts()[:10]
        s, inv, terms = _load(conn, co)
        drop = lambda x, what: dict({'what': what}, **{k: v for k, v in x.items() if k not in ('status', 'invoice_id', 'client' if 'job' in x else '') and v != ''})
        return ([drop(x, 'guarantee') for x in _guarantees(conn, co, terms, today) if _needs(x)] + [drop(x, 'invoice ' + x['status']) for x in _payments(conn, co, inv, terms, today)]
                + [drop(x, 'no invoice yet') for x in _to_invoice(conn, co, inv, s, terms, today)])
    except Exception as e:
        print('[ma-money] not in the daily read: %s: %s' % (type(e).__name__, e))
        return []


def _clients(conn, co, terms, s, need):
    """Clients of the ATS and of the invoices, the ones that are needed now first."""
    names = {}
    for sql in ("SELECT client FROM mandates WHERE owner_id=? AND COALESCE(client,'')<>'' AND COALESCE(status,'')<>'central' ORDER BY id DESC", "SELECT buyer_name FROM invoices WHERE owner_id=? AND COALESCE(buyer_name,'')<>'' ORDER BY id DESC",
                "SELECT client FROM ma_client_terms WHERE company_id=? AND client<>''", "SELECT client_name FROM finance_client WHERE company_id=? AND COALESCE(client_name,'')<>''"):
        for r in conn.execute(sql, (co,)):
            names.setdefault(F.ckey(r[0]), r[0].strip())
    for k in ('', F.ckey(mp.POOL)):
        names.pop(k, None)
    out = []
    for k, n in names.items():
        v = terms.saved(n)
        out.append(dict(v, client=n, needed=k in need, missing=[LIMITS[x][2].lower() for x in LIMITS if v[x] is None]))
    return sorted(out, key=lambda c: (not (c['needed'] and c['missing']), c['client'].lower()))


@bp.route('', methods=['GET'])
@_admin
def read(conn, co):
    """Money points of the Memory Agent: joined people without an invoice, invoices due soon and overdue, guarantees that end, terms of the clients. ?view=now (default, the first rows of each), invoice, payments, guarantee or terms (25 per page)."""
    view, offset, today = request.args.get('view') or 'now', max(0, _int(request.args.get('offset'))), ts()[:10]
    if view not in ('now', 'invoice', 'payments', 'guarantee', 'terms'):
        raise Bad('view must be now, invoice, payments, guarantee or terms.')
    s, inv, terms = _load(conn, co)
    a, b, g = _to_invoice(conn, co, inv, s, terms, today), _payments(conn, co, inv, terms, today), _guarantees(conn, co, terms, today)
    soon, over = [x for x in g if _needs(x)], [x for x in b if x['status'] == 'overdue']
    cs = _clients(conn, co, terms, s, {F.ckey(x['client']) for x in a + b + g})
    st = J._settings(conn, co)
    out = {'view': view, 'as_of': today, 'tasks_on': bool(st and st['is_on']), 'general': terms.general,
           'counts': {'invoice': len(a), 'overdue': len(over), 'due_soon': len(b) - len(over), 'guarantee': len(soon), 'terms': sum(bool(c['needed'] and c['missing']) for c in cs)},
           'overdue_amount': sum(x['amount'] for x in over)}
    if view == 'now':
        return dict(out, invoice=a[:NOW], payments=b[:NOW], guarantee=soon[:NOW], terms_not_saved=[c['client'] for c in cs if c['needed'] and c['missing']][:NOW])
    rows = {'invoice': a, 'payments': b, 'guarantee': g, 'terms': cs}[view]
    end = offset + PAGE
    rows, total = rows[offset:end], len(rows)
    return dict(out, rows=rows, saved_terms={x['client']: terms.saved(x['client']) for x in rows}, total=total, next_offset=end if end < total else None)


# ══════════════════════════════════════════════════════════════════════════
#  Changes, on the screen only
# ══════════════════════════════════════════════════════════════════════════
def _screen_only(d):
    if _via(d) == 'claude':
        raise Bad('This is on the ATS screen only: MA Desk, Money.', 403)


@bp.route('/terms', methods=['POST'])
@_admin
def save_terms(conn, co):
    d = _body()
    _screen_only(d)
    client, v = ' '.join(str(d.get('client') or '').split())[:120], {}
    key = F.ckey(client)
    if not key:
        raise Bad('Which client?')
    for k, (low, high, what) in LIMITS.items():
        x = str(d.get(k) if d.get(k) is not None else '').strip()
        if x and not (x.isascii() and x.isdigit() and low <= int(x) <= high):
            raise Bad('%s must be a whole number from %d to %d, or empty.' % (what, low, high))
        v[k] = int(x) if x else None
    _lock(conn)
    # only the payment days: the TDS and the e-mail address of the client in Finance stay as they are
    conn.execute('INSERT INTO finance_client (company_id, client_key, client_name, payment_days) VALUES (?,?,?,?) ON CONFLICT(company_id, client_key) DO UPDATE SET payment_days=excluded.payment_days',
                 (co, key, client, v['payment_days'] or 0))
    conn.execute('INSERT OR REPLACE INTO ma_client_terms (company_id, client_key, client, guarantee_days, invoice_after_days, updated_by, updated_at) VALUES (?,?,?,?,?,?,?)',
                 (co, key, client, v['guarantee_days'], v['invoice_after_days'], int(real_user_id() or 0), ts()))
    conn.commit()
    return dict(v, client=client)


@bp.route('/people/<int:cid>', methods=['POST'])
@_admin
def person(conn, co, cid):
    d = _body()
    _screen_only(d)
    _lock(conn)
    if not mp._cand(conn, co, cid):
        raise Bad('Not found.', 404)
    no = bool(d.get('no_invoice'))
    _mark(conn, co, cid, no_invoice=int(no), **({} if no else {'invoice_asked': 0}))
    if no:
        _drop(conn, co, cid, 'ma_inv')
    conn.commit()
    return {'candidate_id': cid, 'no_invoice': no}


# ══════════════════════════════════════════════════════════════════════════
#  Tasks for the admin
# ══════════════════════════════════════════════════════════════════════════
def _mark(conn, co, cid, **kw):
    conn.execute('INSERT OR IGNORE INTO ma_money_people (company_id, candidate_id) VALUES (?,?)', (co, cid))
    conn.execute('UPDATE ma_money_people SET %s, updated_at=? WHERE company_id=? AND candidate_id=?' % ', '.join(k + '=?' for k in kw), (*kw.values(), ts(), co, cid))


def _drop(conn, co, cid, rule):
    conn.execute('DELETE FROM reminders WHERE owner_id=? AND candidate_id=? AND auto_rule=? AND done=0', (co, cid, '%s:%d' % (rule, cid)))


def _task(conn, co, c, rule, note, notes, day, who):
    row = {'candidate_id': c['id'], 'mandate_id': c['mandate_id'], 'candidate_name': c['name'] or '', 'mandate_label': ' — '.join(x for x in (c['role'], c['client']) if x), 'note': note, 'notes': notes,
           'due_at': day + 'T11:00:00', 'done': 0, 'stage': 'todo', 'created_at': ts(), 'updated_at': ts(), 'owner_id': co, 'created_by': 0, 'assigned_to': who, 'priority': 'high',
           'tags': json.dumps(['Money']), 'auto_rule': '%s:%d' % (rule, c['id']), 'list_id': 0}
    conn.execute('INSERT INTO reminders (%s) VALUES (%s)' % (','.join(row), ','.join('?' * len(row))), list(row.values()))


def _joined_at(conn, c):
    r = conn.execute("SELECT to_stage, created_at FROM stage_history WHERE candidate_id=? AND COALESCE(to_stage,'')<>'' AND COALESCE(from_stage,'')<>to_stage ORDER BY id DESC LIMIT 1", (c['id'],)).fetchone()
    return r['created_at'] if r and J._state(r['to_stage']) == 'joined' else ''


def _ops(conn, co):
    """What the tasks need, as a list of changes. Reads only."""
    st, ops, today = J._settings(conn, co), [], ts()[:10]
    if not st or not st['is_on']:
        return ops
    who = J._caller({u['id'] for u in J.callers(conn, co)}, {'caller_id': 0, 'started_by': st['started_by']}, {'caller_id': 0})
    s, inv, terms = _load(conn, co)
    people = {c['id']: c for c in _joined(conn, co)}
    need = {x['candidate_id']: x for x in _to_invoice(conn, co, inv, s, terms, today) if 'check' not in x}
    seen = {r['candidate_id']: r for r in conn.execute('SELECT * FROM ma_money_people WHERE company_id=?', (co,))}
    tasks = {(r['auto_rule'].split(':')[0], r['candidate_id']) for r in conn.execute("SELECT auto_rule, candidate_id FROM reminders WHERE owner_id=? AND done=0 AND (auto_rule LIKE 'ma_inv:%' OR auto_rule LIKE 'ma_guar:%')", (co,))}
    have = {i['candidate_id'] for i in inv}
    for rule, cid in tasks:
        if rule == 'ma_inv' and cid in have:
            ops.append(lambda cid=cid: conn.execute("UPDATE reminders SET done=1, stage='done', completed_at=?, updated_at=? WHERE owner_id=? AND candidate_id=? AND auto_rule=? AND done=0", (ts(), ts(), co, cid, 'ma_inv:%d' % cid)))
        elif cid not in people or (rule == 'ma_inv' and cid not in need):
            ops.append(lambda rule=rule, cid=cid: _drop(conn, co, cid, rule))
    for cid, r in seen.items():                             # a person who is not at Joined any more can be asked about again
        if cid not in people and (r['invoice_asked'] or r['guarantee_asked']):
            ops.append(lambda cid=cid: _mark(conn, co, cid, invoice_asked=0, guarantee_asked=''))
    for cid, c in people.items():
        r = seen.get(cid)
        if cid in need and not (r and r['invoice_asked']) and _joined_at(conn, c) >= st['started_at']:
            x = need[cid]

            def ask(c=c, x=x):
                _mark(conn, co, c['id'], invoice_asked=1)
                if not conn.execute("SELECT 1 FROM reminders WHERE owner_id=? AND candidate_id=? AND done=0 AND (auto_rule='stage:joined' OR note LIKE '%invoice%')", (co, c['id'])).fetchone():
                    _task(conn, co, c, 'ma_inv', 'Make the invoice: %s' % (c['name'] or ''), 'Joined on %s. The ATS does not make or send it by itself.' % x['joining_date']
                          + (' Client %s.' % x['terms'] if x.get('terms') else ''), max(today, x['invoice_on'] or today), who)
            ops.append(ask)
        end, note = _guarantee_end(c, terms)
        asked = r['guarantee_asked'] if r else ''
        if asked and asked != end:
            ops.append(lambda cid=cid: (_drop(conn, co, cid, 'ma_guar'), _mark(conn, co, cid, guarantee_asked='')))
        elif end and not asked and today <= end <= _plus(WARN, today):
            ops.append(lambda c=c, end=end, note=note: (_mark(conn, co, c['id'], guarantee_asked=end),
                                                        _task(conn, co, c, 'ma_guar', 'Guarantee of %s ends on %s' % (c['name'] or '', J._nice(end)),
                                                              'Check that they still work there and that everything is fine.' + (' Client %s.' % note if note else ''), today, who)))
    return ops


def sync(conn, co):
    """Commits. Writes nothing when nothing differs."""
    for _ in range(3):
        if not _ops(conn, co):
            return
        _lock(conn)
        for op in _ops(conn, co):
            op()
        conn.commit()
