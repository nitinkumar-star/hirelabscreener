"""
Memory Agent: calls from the offer to the joining day (MA, Wave 2A). No AI call here.

Off until a company admin presses Start on the MA Desk, tab Joining. Then for
everybody whose offer is accepted (stage Placed, or an own stage with "offer"):

  every 14 days from the offer, 7 days before, 3 days before and on the joining
  day. A 14-day call in the last 7 days is left out. Without a joining date only
  the next 14-day call is planned, and the admin is asked for the date.

People who had the offer before Start are taken in only if their joining date is
still to come. If the date moves, calls that were made stay and the coming ones
are planned again. If the person leaves the process, the open calls stop.

Every call is also a task (reminders). The plan follows the ATS by sync(): it
runs every minute in the reminder loop and after every change here, and writes
only what differs. So no stage change depends on it.

Calls 30 and 60 days after joining are a switch of their own, OFF at first. They
ask one thing: is the person still there?

The stage never moves by itself: on the joining day the admin gets a point
"Did they join?", and only a yes moves the person to Joined.

Routes, company admins
  GET  /api/ma/joining                     ?view=all|today|risks &offset=
  POST /api/ma/joining/settings            {"on", "caller_id", "after_calls"}        screen only
  POST /api/ma/joining/<id>                {"offer_date", "joining_date", "caller_id"}  screen only
  POST /api/ma/joining/calls/<id>/result
Routes, the team member who makes the calls: only calls assigned to them, no money
  GET  /api/joining-calls
  POST /api/joining-calls/<id>/result
"""

import datetime
import json
from functools import wraps

from flask import Blueprint, jsonify, request

from modules import ma_points as mp, register_migration
from modules.ra_search import Bad, _admin, _body, _int, _lock, _via
from modules.shared import _core, effective_company_id, get_db, login_required, real_user_id, ts

bp = Blueprint('ma_joining', __name__, url_prefix='/api/ma/joining')
mine = Blueprint('ma_joining_mine', __name__, url_prefix='/api/joining-calls')

EVERY, LAST, PAGE = 14, 7, 25
KINDS = {'regular': 'Every 14 days', 'before7': '7 days before joining', 'before3': '3 days before joining', 'day': 'Joining day', 'retry': 'Try again, no answer',
         'after30': '30 days after joining', 'after60': '60 days after joining'}
AFTER = {30: 'after30', 60: 'after60'}
OUTCOMES = {'spoke': 'Spoke', 'no_answer': 'No answer'}
OFFERS = {'none': 'No other offer', 'counter': 'Counter offer', 'other': 'Another offer'}
RULE = 'ma_join'                                            # reminders.auto_rule of these tasks: ma_join:<call id>
ASK_DATE, ASK_JOINED = 'joining|date', 'stage|joined'


@register_migration
def migrate(conn):
    for sql in (
        '''CREATE TABLE IF NOT EXISTS ma_joining_settings (
            company_id INTEGER PRIMARY KEY, is_on INTEGER DEFAULT 0, caller_id INTEGER DEFAULT 0,
            started_at TEXT DEFAULT '', started_by INTEGER DEFAULT 0, updated_at TEXT DEFAULT ''
        )''',
        '''CREATE TABLE IF NOT EXISTS ma_joinings (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, candidate_id INTEGER NOT NULL,
            offer_date TEXT NOT NULL, joining_date TEXT DEFAULT '', moved TEXT DEFAULT '[]', caller_id INTEGER DEFAULT 0,
            status TEXT DEFAULT 'active', created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '',
            UNIQUE (company_id, candidate_id)
        )''',
        '''CREATE TABLE IF NOT EXISTS ma_joining_calls (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, joining_id INTEGER NOT NULL,
            due_date TEXT NOT NULL, kind TEXT NOT NULL, status TEXT DEFAULT 'planned', reminder_id INTEGER DEFAULT 0, assigned_to INTEGER DEFAULT 0,
            outcome TEXT DEFAULT '', resigned TEXT DEFAULT '', date_ok TEXT DEFAULT '', said_date TEXT DEFAULT '', other_offer TEXT DEFAULT '', note TEXT DEFAULT '',
            done_at TEXT DEFAULT '', done_by INTEGER DEFAULT 0, via TEXT DEFAULT '', words TEXT DEFAULT '', earlier TEXT DEFAULT '', created_at TEXT DEFAULT ''
        )''',
        'CREATE INDEX IF NOT EXISTS idx_ma_jcalls ON ma_joining_calls(company_id, joining_id, status)',
        'CREATE INDEX IF NOT EXISTS idx_ma_jcalls_who ON ma_joining_calls(company_id, assigned_to, status)',
    ):
        conn.execute(sql)
    for table, col in (('ma_joining_settings', 'after_calls INTEGER DEFAULT 0'), ('ma_joining_calls', "still_there TEXT DEFAULT ''")):
        if col.split()[0] not in {r[1] for r in conn.execute('PRAGMA table_info(%s)' % table)}:
            conn.execute('ALTER TABLE %s ADD COLUMN %s' % (table, col))
    conn.commit()


# ══════════════════════════════════════════════════════════════════════════
#  The plan
# ══════════════════════════════════════════════════════════════════════════
def plan(offer, joining, today):
    """{date: kind} of the calls from today on."""
    out = {}
    if joining:
        limit = mp._plus(-LAST, joining)
        d = mp._plus(EVERY, offer)
        while d < limit:
            out[d] = 'regular'
            d = mp._plus(EVERY, d)
        for days, kind in ((7, 'before7'), (3, 'before3')):
            if mp._plus(-days, joining) > offer:
                out[mp._plus(-days, joining)] = kind
        out[joining] = 'day'
        return {d: k for d, k in out.items() if d >= today}
    d = mp._plus(EVERY, offer)
    while d < today:
        d = mp._plus(EVERY, d)
    return {d: 'regular'}


def plan_after(joining, calls, today):
    """The calls after joining, until one of them says that the person has left."""
    told = [k['still_there'] for k in sorted(calls, key=lambda k: (k['done_at'], k['id'])) if k['status'] == 'done' and k['still_there']]
    if not joining or (told and told[-1] == 'no'):
        return {}
    return {d: k for d, k in ((mp._plus(n, joining), k) for n, k in AFTER.items()) if d >= today}


def _is_after(k, joining):
    """Is this a call after joining? A second try belongs to the call it follows."""
    return k['kind'] in AFTER.values() or (k['kind'] == 'retry' and bool(joining) and k['due_date'] > mp._plus(min(AFTER), joining))


def _state(stage):
    """active: offer accepted, not joined yet. joined. stopped: anything else."""
    k = mp._key(stage)
    if 'not join' in k or mp._bucket(stage) not in ('offer', 'placed'):
        return 'stopped'
    return 'joined' if 'joined' in k else 'active'


def _offer_at(conn, c):
    """When the present run of offer stages began."""
    at = ''
    for r in conn.execute("SELECT to_stage, created_at FROM stage_history WHERE candidate_id=? AND COALESCE(to_stage,'')<>'' ORDER BY id DESC", (c['id'],)):
        if _state(r['to_stage']) == 'stopped':
            break
        at = r['created_at'] or at
    return at or c['created_at'] or ts()


def _settings(conn, co):
    return conn.execute('SELECT * FROM ma_joining_settings WHERE company_id=?', (co,)).fetchone()


def callers(conn, co):
    return [{'id': r['id'], 'name': r['display_name'] or r['username'] or ''} for r in conn.execute(
        "SELECT id, display_name, username FROM users WHERE company_id=? AND status='approved' AND COALESCE(role,'')<>'freelancer_sourcer' ORDER BY id", (co,))]


def _caller(ok_ids, st, j):
    return next((u for u in (j['caller_id'], st['caller_id'], st['started_by']) if u in ok_ids), 0)


def _day(v):
    try:
        return datetime.date.fromisoformat(str(v or '').strip()[:10]).isoformat()
    except ValueError:
        return ''


def _people(conn, co):
    """Everybody at an offer stage, and everybody who already has a plan."""
    return {r['id']: r for r in conn.execute(
        "SELECT c.id, c.name, c.stage, c.phone, c.mandate_id, c.joining_date, c.created_at, m.role, m.client FROM candidates c LEFT JOIN mandates m ON m.id=c.mandate_id AND m.owner_id=c.owner_id "
        "WHERE c.owner_id=? AND (LOWER(c.stage) LIKE '%offer%' OR LOWER(c.stage) LIKE '%placed%' OR LOWER(c.stage) LIKE '%joined%' "
        "OR c.id IN (SELECT candidate_id FROM ma_joinings WHERE company_id=?))", (co, co))}


def _stop(conn, k, status='cancelled'):
    """Close one planned call together with its open task."""
    conn.execute("UPDATE ma_joining_calls SET status=? WHERE id=? AND status='planned'", (status, k['id']))
    if k['reminder_id']:
        conn.execute('DELETE FROM reminders WHERE id=? AND owner_id=? AND auto_rule=? AND done=0', (k['reminder_id'], k['company_id'], '%s:%d' % (RULE, k['id'])))


def _task(conn, co, k, c, who):
    row = {'candidate_id': c['id'], 'mandate_id': c['mandate_id'], 'candidate_name': c['name'] or '', 'mandate_label': ' — '.join(x for x in (c['role'], c['client']) if x),
           'note': 'Joining call: %s (%s)' % (c['name'] or '', KINDS[k['kind']].lower()),
           'notes': ('Ask: still working there? Is everything fine?' if _is_after(k, _day(c['joining_date'])) else 'Ask: resignation given? Is the joining date still right? Any other offer?')
                    + ' Then save the result under Joining calls.',
           'due_at': k['due_date'] + 'T11:00:00', 'done': 0, 'stage': 'todo', 'created_at': ts(), 'updated_at': ts(), 'owner_id': co, 'created_by': 0,
           'assigned_to': who, 'priority': 'high' if k['kind'] in ('before3', 'day') else 'medium', 'tags': json.dumps(['Joining']), 'auto_rule': '%s:%d' % (RULE, k['id']), 'list_id': 0}
    rid = conn.execute('INSERT INTO reminders (%s) VALUES (%s)' % (','.join(row), ','.join('?' * len(row))), list(row.values())).lastrowid
    conn.execute('UPDATE ma_joining_calls SET reminder_id=?, assigned_to=? WHERE id=?', (rid, who, k['id']))


def _ask(conn, co, c, action, key, text, new, det, again=False):
    proof = {'source': 'ats', 'date': ts()[:10], 'message_id': '', 'quote': '', 'from_company': ''}
    old = mp.present(conn, co, action, c['id'], c['mandate_id'], det, new)[0]
    return mp.save_point(conn, co, 'ats', 'joining', action, key, {c['id']}, c['mandate_id'], '', [], mp.clean(text, 240), old, new, det, proof, c['id'], again)


def _close_point(conn, co, p, why):
    conn.execute("UPDATE ma_points SET status='Out of date' WHERE id=?", (p['id'],))
    mp._log(conn, co, p['id'], 'out of date', why)


def _points(conn, co, c, state, jd, today):
    """What the admin must be asked, and questions that are answered by now."""
    ops, rows = [], conn.execute("SELECT * FROM ma_points WHERE company_id=? AND candidate_id=? AND same_key IN (?,?) ORDER BY id DESC", (co, c['id'], ASK_DATE, ASK_JOINED)).fetchall()
    dates, joins = [p for p in rows if p['same_key'] == ASK_DATE], [p for p in rows if p['same_key'] == ASK_JOINED]
    is_open = lambda p: p['status'] in mp.OPEN + ('Approved',)
    for p in dates:
        if is_open(p) and (jd or state != 'active'):
            ops.append(lambda p=p: _close_point(conn, co, p, 'the date is saved' if jd else 'the person is not at an offer any more'))
    for p in joins:
        day = mp._js(p['details'], {}).get('for_date')
        if p['status'] in mp.OPEN and day and (day != jd or state != 'active'):
            ops.append(lambda p=p: _close_point(conn, co, p, 'the joining date or the stage changed'))
    if ops or state != 'active':
        return ops
    if not jd and not dates:
        ops.append(lambda: _ask(conn, co, c, 'none', ASK_DATE, '%s has accepted the offer, but no joining date is saved. When do they join?' % (c['name'] or ''), '', {}))
    if jd and jd <= today and not any(is_open(p) for p in joins) and not any(mp._js(p['details'], {}).get('for_date') == jd for p in joins):
        ops.append(lambda: _ask(conn, co, c, 'stage', ASK_JOINED, 'The joining day of %s was %s. Did they join?' % (c['name'] or '', jd) if jd < today
                                else '%s joins today. Did they join?' % (c['name'] or ''), 'Joined', {'for_date': jd}, True))
    return ops


def _ops(conn, co):
    """What differs between the ATS and the plan, as a list of changes. Reads only."""
    st, ops, today = _settings(conn, co), [], ts()[:10]
    if not st:
        return ops
    if not st['is_on']:
        return [lambda k=k: _stop(conn, k) for k in conn.execute("SELECT * FROM ma_joining_calls WHERE company_id=? AND status='planned'", (co,)).fetchall()]
    people, ok_ids = _people(conn, co), {u['id'] for u in callers(conn, co)}
    have = {j['candidate_id']: j for j in conn.execute('SELECT * FROM ma_joinings WHERE company_id=?', (co,))}
    calls = {}
    for k in conn.execute("SELECT * FROM ma_joining_calls WHERE company_id=? AND status<>'cancelled'", (co,)):
        calls.setdefault(k['joining_id'], []).append(k)

    def new(c, at, jd):
        conn.execute('INSERT OR IGNORE INTO ma_joinings (company_id, candidate_id, offer_date, joining_date, created_at, updated_at) VALUES (?,?,?,?,?,?)',
                     (co, c['id'], min(_day(at) or today, today), jd, ts(), ts()))

    def upd(j, **kw):
        conn.execute('UPDATE ma_joinings SET %s, updated_at=? WHERE id=?' % ', '.join(x + '=?' for x in kw), (*kw.values(), ts(), j['id']))

    def call(j, d, kind):
        conn.execute('INSERT INTO ma_joining_calls (company_id, joining_id, due_date, kind, created_at) VALUES (?,?,?,?,?)', (co, j['id'], d, kind, ts()))

    def forget(j):
        for k in conn.execute('SELECT * FROM ma_joining_calls WHERE joining_id=?', (j['id'],)).fetchall():
            _stop(conn, k)
        conn.execute('DELETE FROM ma_joining_calls WHERE joining_id=?', (j['id'],))
        conn.execute('DELETE FROM ma_joinings WHERE id=?', (j['id'],))

    for cid, c in people.items():
        state, jd, j = _state(c['stage']), _day(c['joining_date']), have.get(cid)
        if not j:
            if state == 'active':
                at = _offer_at(conn, c)
                if jd >= today or at >= st['started_at']:
                    ops.append(lambda c=c, at=at, jd=jd: new(c, at, jd))
            elif state == 'joined' and st['after_calls'] and jd and plan_after(jd, [], today):
                ops.append(lambda c=c, jd=jd: new(c, jd, jd))
            continue
        mycalls = calls.get(j['id'], [])
        planned = [k for k in mycalls if k['status'] == 'planned']
        if j['status'] != state:
            kw = {'status': state, 'joining_date': jd}
            if j['status'] == 'stopped' and state == 'active':        # a new offer: a new count
                kw.update(offer_date=min(_day(_offer_at(conn, c)) or today, today), moved='[]')
            ops.append(lambda j=j, kw=kw: upd(j, **kw))
        elif state == 'stopped':
            ops += [lambda k=k: _stop(conn, k) for k in planned]
        elif j['joining_date'] != jd:
            moved = mp._js(j['moved'], [])
            if j['joining_date'] and jd:
                moved = (moved + [{'from': j['joining_date'], 'to': jd, 'at': today}])[-10:]
            ops.append(lambda j=j, jd=jd, moved=moved: upd(j, joining_date=jd, moved=json.dumps(moved)))
        else:
            after = state == 'joined'
            want = plan(j['offer_date'], jd, today) if not after else plan_after(jd, mycalls, today) if st['after_calls'] else {}
            wrong = [k for k in planned if _is_after(k, jd) != after or (after and not st['after_calls'])]
            ops += [lambda k=k: _stop(conn, k) for k in wrong]
            planned = [k for k in planned if k not in wrong]
            there = {k['due_date'] for k in mycalls}
            for k in planned:
                if k['due_date'] >= today and k['kind'] != 'retry' and want.get(k['due_date']) != k['kind']:
                    ops.append(lambda k=k: _stop(conn, k))
                    there.discard(k['due_date'])
            ops += [lambda j=j, d=d, kind=kind: call(j, d, kind) for d, kind in want.items() if d not in there]
            who = _caller(ok_ids, st, j)
            for k in planned:
                if not k['reminder_id']:
                    ops.append(lambda k=k, c=c, who=who: _task(conn, co, k, c, who) if conn.execute("SELECT 1 FROM ma_joining_calls WHERE id=? AND status='planned'", (k['id'],)).fetchone() else None)
                elif k['assigned_to'] != who:
                    ops.append(lambda k=k, who=who: (conn.execute('UPDATE ma_joining_calls SET assigned_to=? WHERE id=?', (who, k['id'])),
                                                     conn.execute('UPDATE reminders SET assigned_to=?, updated_at=? WHERE id=? AND owner_id=? AND auto_rule=? AND done=0',
                                                                  (who, ts(), k['reminder_id'], co, '%s:%d' % (RULE, k['id'])))))
        if j['status'] == state and j['joining_date'] == jd or state != 'active':
            ops += _points(conn, co, c, state, jd, today)
    ops += [lambda j=j: forget(j) for cid, j in have.items() if cid not in people]         # the candidate was deleted
    return ops


def sync(conn, co):
    """Bring calls, tasks and questions in line with the ATS. Commits. Writes nothing when nothing differs."""
    for _ in range(6):                                      # a new plan needs three rounds: person, calls, tasks
        if not _ops(conn, co):
            return
        _lock(conn)
        for op in _ops(conn, co):
            op()
        conn.commit()


def tick(conn):
    """Every minute, from the reminder loop. There is no user there, so it runs in an empty request."""
    cos = [r[0] for r in conn.execute('SELECT company_id FROM ma_joining_settings WHERE is_on=1')]
    if cos:
        with _core().app.test_request_context():
            for co in cos:
                try:
                    sync(conn, co)
                except Exception as e:
                    conn.rollback()
                    print('[ma] joining calls of company %s: %s: %s' % (co, type(e).__name__, e))
                try:
                    from modules import ma_money
                    ma_money.sync(conn, co)
                except Exception as e:
                    conn.rollback()
                    print('[ma] money tasks of company %s: %s: %s' % (co, type(e).__name__, e))


# ══════════════════════════════════════════════════════════════════════════
#  Risks and showing
# ══════════════════════════════════════════════════════════════════════════
def _nice(d):
    return datetime.date.fromisoformat(d).strftime('%d %b %Y').lstrip('0') if d else ''


def risks(j, calls):
    done = sorted((k for k in calls if k['status'] == 'done' and k['done_at'][:10] >= j['offer_date']), key=lambda k: k['done_at'], reverse=True)
    last = lambda f: next((k for k in done if k[f]), None)
    if j['status'] == 'joined':
        done = [k for k in done if _is_after(k, j['joining_date'])]
        gone = last('still_there')
        return (['Does not work there any more'] if gone and gone['still_there'] == 'no' else []) + (['No answer twice'] if len(done) > 1 and done[0]['outcome'] == done[1]['outcome'] == 'no_answer' else [])
    out, moved = [], mp._js(j['moved'], [])
    r, o, d = last('resigned'), last('other_offer'), last('date_ok')
    if r and r['resigned'] == 'no':
        out.append('Resignation is not given')
    if o and o['other_offer'] in ('counter', 'other'):
        out.append(OFFERS[o['other_offer']])
    if moved:
        out.append('The joining date moved from %s to %s' % (_nice(moved[-1]['from']), _nice(moved[-1]['to'])))
    if d and d['date_ok'] == 'no' and d['said_date'] != j['joining_date'] and not (moved and moved[-1]['at'] >= d['done_at'][:10]):
        out.append('The person says the joining date is not right' + (': %s' % _nice(d['said_date']) if d['said_date'] else ''))
    if len(done) > 1 and done[0]['outcome'] == done[1]['outcome'] == 'no_answer':
        out.append('No answer twice')
    return out


def _call_out(k, today, task_done=()):
    x = {'call_id': k['id'], 'date': k['due_date'], 'why': KINDS[k['kind']], 'status': k['status']}
    if k['status'] == 'planned':
        x['status'] = 'result missing' if k['reminder_id'] in task_done else 'due today' if k['due_date'] == today else 'late' if k['due_date'] < today else 'planned'
    if k['status'] == 'done':
        x.update(done_at=k['done_at'], result=OUTCOMES[k['outcome']], outcome=k['outcome'], resigned=k['resigned'], date_ok=k['date_ok'], said_date=k['said_date'], other_offer=k['other_offer'], still_there=k['still_there'], note=k['note'])
    return x


def _task_done(conn, co):
    return {r[0] for r in conn.execute('SELECT id FROM reminders WHERE owner_id=? AND done=1 AND auto_rule LIKE ?', (co, RULE + ':%'))}


def everybody(conn, co):
    """All open joinings, the ones that need something first."""
    people, today, done = _people(conn, co), ts()[:10], _task_done(conn, co)
    names, st, calls, out = {u['id']: u['name'] for u in callers(conn, co)}, _settings(conn, co), {}, []
    for k in conn.execute("SELECT * FROM ma_joining_calls WHERE company_id=? AND status<>'cancelled' ORDER BY due_date, id", (co,)):
        calls.setdefault(k['joining_id'], []).append(k)
    for j in conn.execute("SELECT * FROM ma_joinings WHERE company_id=? AND status IN ('active','joined')", (co,)):
        c, joined = people.get(j['candidate_id']), j['status'] == 'joined'
        if not c or (joined and not any(k['status'] == 'planned' for k in calls.get(j['id'], []))):
            continue
        ks = [_call_out(k, today, done) for k in calls.get(j['id'], [])]
        nxt = next((k for k in ks if k['status'] in ('late', 'result missing', 'due today', 'planned')), None)
        out.append({'id': j['id'], 'candidate_id': c['id'], 'name': c['name'] or '', 'phone': c['phone'] or '', 'job': mp._job_name(c), 'stage': c['stage'] or '', 'offer_date': j['offer_date'], 'joining_date': j['joining_date'],
                    'risks': risks(j, calls.get(j['id'], [])), 'next_call': nxt, 'calls': ks, 'caller_id': j['caller_id'], 'caller': names.get(_caller(set(names), st, j), '') if st else '',
                    'joined': joined, 'need': '' if joined else 'joining date' if not j['joining_date'] else 'did they join' if j['joining_date'] <= today else ''})
    due = lambda p: bool(p['next_call'] and p['next_call']['status'] != 'planned')
    return sorted(out, key=lambda p: (not due(p), not p['risks'], (p['next_call'] or {}).get('date') or '9', p['id']))


def is_today(p):
    return bool(p['need'] or p['next_call'] and p['next_call']['status'] != 'planned')


def for_today(conn, co):
    """Short rows for the daily read: calls that are due, risks, and what is missing."""
    st = _settings(conn, co)
    if not st or not st['is_on']:
        return 'off: the admin can start the joining calls on the MA Desk', []
    rows = [p for p in everybody(conn, co) if is_today(p) or p['risks']]
    return 'on', [dict({'candidate_id': p['candidate_id'], 'name': p['name'], 'job': p['job'], 'joining_date': p['joining_date'] or 'not saved'},
                       **{k: v for k, v in (('risks', p['risks']), ('call', {x: p['next_call'][x] for x in ('call_id', 'date', 'why', 'status')} if is_today(p) and p['next_call'] else None), ('caller', p['caller'])) if v}) for p in rows]


@bp.route('', methods=['GET'])
@_admin
def read(conn, co):
    """Joining calls of the Memory Agent: people between offer and joining, their planned and past calls, results and risks. ?view=all (default), today (calls that are due and missing dates) or risks. 25 per page."""
    st, view, offset = _settings(conn, co), request.args.get('view') or 'all', max(0, _int(request.args.get('offset')))
    if view not in ('all', 'today', 'risks'):
        raise Bad('view must be all, today or risks.')
    on, us = bool(st and st['is_on']), callers(conn, co)
    base = {'on': on, 'callers': us, 'caller_id': st['caller_id'] if st else 0, 'after_calls': bool(st and st['after_calls']), 'started_at': (st['started_at'] if st else '')[:10]}
    if not on:
        t, first = ts()[:10], st['started_at'] if st else ''
        near, old = [], 0
        for c in _people(conn, co).values():
            if _state(c['stage']) == 'active':
                jd, at = _day(c['joining_date']), _offer_at(conn, c)
                if jd >= t or (first and at >= first):
                    near.append({'name': c['name'] or '', 'job': mp._job_name(c), 'offer_date': _day(at), 'joining_date': jd, 'calls': sorted(plan(min(_day(at) or t, t), jd, t))})
                else:
                    old += 1
        return dict(base, preview=near[:PAGE], preview_total=len(near), left_out=old)
    ps = everybody(conn, co)
    rows = [p for p in ps if view == 'all' or (view == 'today' and is_today(p)) or (view == 'risks' and p['risks'])]
    end = offset + PAGE
    return dict(base, view=view, people=rows[offset:end], total=len(rows), next_offset=end if end < len(rows) else None,
                counts={'all': len(ps), 'today': sum(map(is_today, ps)), 'risks': sum(bool(p['risks']) for p in ps)})


# ══════════════════════════════════════════════════════════════════════════
#  Changes on the screen
# ══════════════════════════════════════════════════════════════════════════
def _screen_only(d):
    if _via(d) == 'claude':
        raise Bad('This is on the ATS screen only: MA Desk, Joining.', 403)


def _valid_caller(conn, co, v):
    u = _int(v)
    if u and u not in {x['id'] for x in callers(conn, co)}:
        raise Bad('Choose a member of your team. A freelancer cannot make these calls.')
    return u


@bp.route('/settings', methods=['POST'])
@_admin
def settings(conn, co):
    d = _body()
    _screen_only(d)
    st, me = _settings(conn, co), int(real_user_id() or 0)
    on = bool(d['on']) if 'on' in d else bool(st and st['is_on'])
    who = _valid_caller(conn, co, d['caller_id']) if 'caller_id' in d else (st['caller_id'] if st else 0)
    after = bool(d['after_calls']) if 'after_calls' in d else bool(st and st['after_calls'])
    _lock(conn)
    conn.execute('INSERT OR IGNORE INTO ma_joining_settings (company_id, started_at) VALUES (?,?)', (co, ts() if on else ''))
    conn.execute("UPDATE ma_joining_settings SET is_on=?, caller_id=?, after_calls=?, started_at=CASE WHEN started_at='' AND ? THEN ? ELSE started_at END, started_by=CASE WHEN ? THEN ? ELSE started_by END, updated_at=? WHERE company_id=?",
                 (int(on), who, int(after), on, ts(), on and not (st and st['is_on']), me, ts(), co))
    conn.commit()
    sync(conn, co)
    return {'on': on, 'caller_id': who, 'after_calls': after}


def _set_joining_date(conn, co, cid, old, new):
    conn.execute('UPDATE candidates SET joining_date=?, updated_at=? WHERE id=? AND owner_id=?', (new, ts(), cid, co))


def _tell_date(cid, old, new):
    core = _core()
    core.log_candidate_event(cid, 'note', 'Joining date: %s' % (new or 'none'))
    core.log_audit('candidate', cid, 'joining_date', old, new)


@bp.route('/<int:jid>', methods=['POST'])
@_admin
def change(conn, co, jid):
    d = _body()
    _screen_only(d)
    _lock(conn)
    j = conn.execute("SELECT * FROM ma_joinings WHERE id=? AND company_id=? AND status='active'", (jid, co)).fetchone()
    c = mp._cand(conn, co, j['candidate_id']) if j else None
    if not c:
        raise Bad('Not found.', 404)
    offer, today = mp._day(d['offer_date'], 'The offer date') if 'offer_date' in d else j['offer_date'], ts()[:10]
    old = _day(c['joining_date'])
    jd = (mp._day(d['joining_date'], 'The joining date') if d['joining_date'] else '') if 'joining_date' in d else old
    if offer > today:
        raise Bad('The offer date is in the future.')
    if jd and jd < offer:
        raise Bad('The joining date is before the offer date.')
    if jd > mp._plus(400, today):
        raise Bad('The joining date is more than a year away. Please check the year.')
    who = _valid_caller(conn, co, d['caller_id']) if 'caller_id' in d else j['caller_id']
    conn.execute('UPDATE ma_joinings SET offer_date=?, caller_id=?, updated_at=? WHERE id=?', (offer, who, ts(), jid))
    if jd != old:
        _set_joining_date(conn, co, c['id'], old, jd)
    conn.commit()
    if jd != old:
        _tell_date(c['id'], old, jd)
    sync(conn, co)
    return {'offer_date': offer, 'joining_date': jd}


# ══════════════════════════════════════════════════════════════════════════
#  The result of a call
# ══════════════════════════════════════════════════════════════════════════
def _choose(d, k, allowed, what):
    v = str(d.get(k) or '').strip().lower()
    if v and v not in allowed:
        raise Bad('%s must be one of: %s.' % (what, ', '.join(allowed)))
    return v


def save_result(conn, co, call_id, d, only=0):
    """Save what came out of one call. only: the team member, who may write their own calls alone."""
    via, today, words = _via(d), ts()[:10], ' '.join(str(d.get('user_words') or '').split())[:500]
    _lock(conn)
    k = conn.execute('SELECT * FROM ma_joining_calls WHERE id=? AND company_id=?', (call_id, co)).fetchone()
    j = conn.execute('SELECT * FROM ma_joinings WHERE id=?', (k['joining_id'],)).fetchone() if k and (not only or k['assigned_to'] == only) else None
    c = mp._cand(conn, co, j['candidate_id']) if j else None
    if not c:
        raise Bad('Not found.', 404)
    if k['status'] not in ('planned', 'done') or j['status'] != ('joined' if _is_after(k, j['joining_date']) else 'active'):
        raise Bad('This call is not planned any more.', 409)
    if via == 'claude':
        if mp._key(d.get('name')) != mp._key(c['name']):
            raise Bad('The name does not fit this call. Read the calls again.', 409)
        if not words:
            raise Bad('user_words is required: what the user said about this call, word for word.')
    if k['status'] == 'planned' and k['due_date'] > today and conn.execute(
            "SELECT 1 FROM ma_joining_calls WHERE joining_id=? AND status='planned' AND due_date<?", (j['id'], k['due_date'])).fetchone():
        raise Bad('There is an earlier call to this person. Save the result there.', 409)
    f = {'outcome': _choose(d, 'outcome', OUTCOMES, 'outcome'), 'resigned': _choose(d, 'resigned', ('yes', 'no'), 'resigned'), 'date_ok': _choose(d, 'date_ok', ('yes', 'no'), 'date_ok'),
         'other_offer': _choose(d, 'other_offer', OFFERS, 'other_offer'), 'said_date': '', 'note': mp.clean(d.get('note'), 300)}
    if not f['outcome']:
        raise Bad('outcome is required: spoke or no_answer.')
    joined = j['status'] == 'joined'
    f['still_there'] = _choose(d, 'still_there', ('yes', 'no'), 'still_there') if joined and f['outcome'] == 'spoke' else ''
    if f['outcome'] == 'no_answer' or joined:
        f.update(resigned='', date_ok='', other_offer='')
    elif f['date_ok'] == 'no' and d.get('new_date'):
        f['said_date'] = mp._day(d['new_date'], 'The new joining date')
        if not today <= f['said_date'] <= mp._plus(400, today):
            raise Bad('The new joining date must be from today on, within a year.')
    if k['status'] == 'done':                               # a correction: the first result is kept
        f['earlier'] = json.dumps(dict({x: k[x] for x in ('outcome', 'resigned', 'date_ok', 'other_offer', 'said_date', 'still_there', 'note', 'done_at', 'done_by')}), ensure_ascii=False)
    else:
        f['done_at'] = ts()
    f.update(status='done', done_by=int(real_user_id() or 0), via=via, words=words)
    conn.execute('UPDATE ma_joining_calls SET %s WHERE id=?' % ', '.join(x + '=?' for x in f), (*f.values(), k['id']))
    if k['reminder_id']:
        conn.execute("UPDATE reminders SET done=1, stage='done', completed_at=?, updated_at=? WHERE id=? AND owner_id=? AND auto_rule=? AND done=0", (ts(), ts(), k['reminder_id'], co, '%s:%d' % (RULE, k['id'])))
    rest = conn.execute("SELECT * FROM ma_joining_calls WHERE joining_id=? AND status='planned' ORDER BY due_date", (j['id'],)).fetchall()
    for x in rest:                                          # this call stands for the late ones; after a talk nobody has to try again
        if x['due_date'] < today or x['due_date'] < k['due_date'] or (x['kind'] == 'retry' and f['outcome'] == 'spoke'):
            _stop(conn, x, 'missed' if x['kind'] != 'retry' else 'cancelled')
    if f['outcome'] == 'no_answer' and k['status'] == 'planned':
        two = conn.execute("SELECT outcome FROM ma_joining_calls WHERE joining_id=? AND status='done' AND (?='' OR due_date>?) ORDER BY done_at DESC, id DESC LIMIT 2", (j['id'], *[j['joining_date'] if joined else ''] * 2)).fetchall()
        tomorrow = mp._plus(1)
        if not (len(two) == 2 and all(x[0] == 'no_answer' for x in two)) and not any(today <= x['due_date'] <= tomorrow for x in rest):
            conn.execute("INSERT INTO ma_joining_calls (company_id, joining_id, due_date, kind, created_at) VALUES (?,?,?,'retry',?)", (co, j['id'], tomorrow, ts()))
    out, old = {'saved': True, 'name': c['name'] or ''}, _day(c['joining_date'])
    direct = f['said_date'] and f['said_date'] != old and via == 'screen' and not only
    if direct:
        _set_joining_date(conn, co, c['id'], old, f['said_date'])
        out['joining_date'] = f['said_date']
    elif f['said_date'] and f['said_date'] != old:
        r = _ask(conn, co, c, 'joining_date', 'joining_date|' + mp._key(f['said_date']), '%s says the joining date is now %s. Change it?' % (c['name'] or '', f['said_date']), f['said_date'], {}, True)
        out.update(point=r['number'], note='The joining date is not changed yet. It waits for a yes of the admin.')
    conn.commit()
    say = [OUTCOMES[f['outcome']]] + [t for t in ({'yes': 'resignation given', 'no': 'resignation not given'}.get(f['resigned']), {'yes': 'joining date is right', 'no': 'joining date is not right'}.get(f['date_ok']),
                                                  OFFERS[f['other_offer']].lower() if f['other_offer'] else '', {'yes': 'still works there', 'no': 'does not work there any more'}.get(f['still_there'])) if t]
    _core().log_candidate_event(c['id'], 'note', ('Call after joining: ' if joined else 'Joining call: ') + ', '.join(say))
    if direct:
        _tell_date(c['id'], old, f['said_date'])
    sync(conn, co)
    ks = conn.execute("SELECT * FROM ma_joining_calls WHERE joining_id=? AND status<>'cancelled' ORDER BY due_date, id", (j['id'],)).fetchall()
    nxt = next((x for x in ks if x['status'] == 'planned'), None)
    out['next_call'] = nxt['due_date'] if nxt else ''
    if not only:
        out['risks'] = risks(conn.execute('SELECT * FROM ma_joinings WHERE id=?', (j['id'],)).fetchone(), ks)
    return out


@bp.route('/calls/<int:kid>/result', methods=['POST'])
@_admin
def result(conn, co, kid):
    return save_result(conn, co, kid, _body())


# ══════════════════════════════════════════════════════════════════════════
#  The team member who makes the calls
# ══════════════════════════════════════════════════════════════════════════
def _member(fn):
    @wraps(fn)
    @login_required
    def inner(*a, **k):
        conn, co, me = get_db(), effective_company_id(), int(real_user_id() or 0)
        try:
            if me not in {u['id'] for u in callers(conn, co)}:
                return jsonify({'ok': False, 'error': 'Not available.'}), 403
            return jsonify({'ok': True, **fn(conn, co, me, *a, **k)})
        except Bad as e:
            conn.rollback()
            return jsonify({'ok': False, 'error': str(e)}), e.code
        finally:
            conn.close()
    return inner


@mine.route('', methods=['GET'])
@_member
def my_calls(conn, co, me):
    """My joining calls: the next open call to each person assigned to me."""
    people, today, done, seen, out = _people(conn, co), ts()[:10], _task_done(conn, co), set(), []
    for k in conn.execute("SELECT k.*, j.candidate_id, j.joining_date, j.status AS jstatus FROM ma_joining_calls k JOIN ma_joinings j ON j.id=k.joining_id AND j.status IN ('active','joined') "
                          "WHERE k.company_id=? AND k.assigned_to=? AND k.status='planned' ORDER BY k.due_date, k.id", (co, me)):
        c = people.get(k['candidate_id'])
        if c and k['joining_id'] not in seen:
            seen.add(k['joining_id'])
            out.append(dict(_call_out(k, today, done), name=c['name'] or '', phone=c['phone'] or '', job=mp._job_name(c), joining_date=k['joining_date'], joined=k['jstatus'] == 'joined'))
    offset = max(0, _int(request.args.get('offset')))
    return {'calls': out[offset:offset + PAGE], 'total': len(out), 'next_offset': offset + PAGE if offset + PAGE < len(out) else None}


@mine.route('/<int:kid>/result', methods=['POST'])
@_member
def my_result(conn, co, me, kid):
    return save_result(conn, co, kid, dict(_body(), via='screen'), only=me)
