"""
Memory Agent: the report card of a client and the note before a call (MA, Wave 3A).
Company admins only, read-only, no AI. Neither page is for the client.

  GET /api/ma/client-report   ?client= &month=2026-12  or  &from= &to=      without client: the list of clients
  GET /api/ma/call-note       ?client=

One client = all jobs under its name and under its other names (Client limits,
"other name of the client").

The numbers are those of the other screens, not a second way of counting:
  shortlisted, shared      ra_report._pipeline, so they are the sum of the Client reports of the jobs
  billed, payment days     finance.load_invoices, as in Finance
  waiting now              ma_today.with_client, as in the daily read
Where a number can differ from another screen, a line under "notes" says why.

An average needs MIN_CASES cases, else it says "not enough data".
"""

import datetime

from flask import Blueprint, request

from modules import finance as F, job_pulse, ma_joining as J, ma_limits as L, ma_money as M, ma_points as mp, ra_report as R
from modules.insight_capture import family_for, reason_label
from modules.ra_notes import company_key
from modules.ra_search import Bad, _admin
from modules.shared import ts

bp = Blueprint('ma_client_report', __name__, url_prefix='/api/ma')

MIN_CASES, SHOW, QUESTIONS = 5, 10, 5
NOT_ENOUGH = 'not enough data'
CHASER = 'Feedback chaser sent to %'                         # written by the ATS itself when a chaser is sent, not by the team
FEEDBACK_AFTER, QUIET_AFTER = 3, 14                         # days after which the call note asks about a CV, a job


# ══════════════════════════════════════════════════════════════════════════
#  Which client
# ══════════════════════════════════════════════════════════════════════════
def _groups(conn, co):
    """[(name, {keys})]: every client once, its other names joined."""
    out = []
    for k, name in L.clients(conn, co).items():
        keys = {k}
        for r in L.for_client(conn, co, name):
            keys.add(r['client_key'])
            if r['kind'] == 'name':
                keys.add(r['value_key'])
        same = next((g for g in out if g[1] & keys), None)
        if same:
            same[1].update(keys)
        else:
            out.append((name, keys))
    return sorted(out, key=lambda g: g[0].lower())


def _client(conn, co, name):
    """{name, names, keys, jobs} of one client. Never a guess."""
    k = company_key(name or '')
    g = next((g for g in _groups(conn, co) if k and k in g[1]), None)
    if not g:
        raise Bad('No job has the client "%s".' % str(name or '')[:60], 404)
    jobs = [m for m in conn.execute("SELECT id, role, client, location, status, created_at, crm_client_id FROM mandates WHERE owner_id=? AND COALESCE(status,'')<>'central' ORDER BY id DESC", (co,)) if company_key(m['client'] or '') in g[1]]
    return {'name': g[0], 'names': sorted({m['client'].strip() for m in jobs}, key=str.lower), 'keys': g[1], 'jobs': jobs}


def _period(args):
    today, m = ts()[:10], (args.get('month') or '').strip()
    if m:
        try:
            a = datetime.date.fromisoformat(m + '-01')
        except ValueError:
            raise Bad('month must look like 2026-12.')
        b = (a.replace(day=28) + datetime.timedelta(days=4)).replace(day=1) - datetime.timedelta(days=1)
        a, b = a.isoformat(), b.isoformat()
    else:
        b = R._day(args.get('to'), 'to') or today
        a = R._day(args.get('from'), 'from') or b[:8] + '01'
    if a > b:
        raise Bad('The first day of the period is after the last day.')
    if a > today:
        raise Bad('This period has not started yet.')
    return a, min(b, today)


# ══════════════════════════════════════════════════════════════════════════
#  The people of the client's jobs
# ══════════════════════════════════════════════════════════════════════════
def _moves(conn, co, mid):
    """{candidate: (row, [stage moves on this job, oldest first])}"""
    out = {c['id']: (c, []) for c in conn.execute('SELECT id, name, stage FROM candidates WHERE mandate_id=? AND owner_id=?', (mid, co))}
    for h in conn.execute("SELECT h.id, h.candidate_id, h.to_stage, h.note, h.created_at FROM stage_history h JOIN candidates c ON c.id=h.candidate_id "
                          "WHERE c.mandate_id=? AND c.owner_id=? AND (COALESCE(h.from_stage,'')<>h.to_stage OR h.note LIKE 'Moved from \"%') ORDER BY h.id", (mid, co)):
        rows = out[h['candidate_id']][1]
        if (h['note'] or '').startswith('Moved from "'):
            rows.clear()
        elif h['to_stage']:
            rows.append(h)
    return out


def _answered(stage):
    """Did the client say something about the CV? A candidate who said no is not feedback of the client."""
    return mp._bucket(stage) in ('interview', 'offer', 'placed') or family_for(stage) == 'client_reject'


def _proved(conn, co):
    """{(candidate, move): real day} where an approved point brought the date of the e-mail."""
    out = {}
    for p in conn.execute("SELECT candidate_id, result, proofs FROM ma_points WHERE company_id=? AND action='stage' AND status='Done'", (co,)):
        first = min([x['date'] for x in mp._js(p['proofs'], []) if x.get('source') == 'email'] or [''])
        if first:
            out[(p['candidate_id'], mp._js(p['result'], {}).get('move'))] = first[:10]
    return out


def _people(conn, co, jobs, a, b):
    """Counts of the period, from the stages people reached on these jobs."""
    n = {'shortlisted': 0, 'shared': 0, 'selected': 0, 'offers_accepted': 0, 'joined': 0, 'rejected': 0, 'dropped_after_offer': 0, 'left_after_joining': 0}
    x = {'undated': 0, 'moved_in': 0, 'moved_out': 0, 'same_day': 0, 'from_mail': 0, 'days': [], 'reasons': {}, 'no_reason': 0}
    proved, inside = _proved(conn, co), lambda d: a <= d <= b
    for m in jobs:
        pipe = R._pipeline(conn, co, m, a, b)[0]
        n['shortlisted'] += pipe['shortlisted']
        n['shared'] += pipe['submitted']
        for k in ('undated', 'moved_in', 'moved_out'):
            x[k] += pipe[k]
        for c, stages, _old in R.reached(conn, co, m['id']):
            def count(key, fits):
                days = [d for s, d in stages if fits(s)]
                hit = bool(days) and (not any(days) or inside(min(d for d in days if d)))
                n[key] += hit
                return hit
            count('selected', lambda s: mp._bucket(s) in ('offer', 'placed') and J._state(s) != 'stopped')
            count('offers_accepted', lambda s: mp._bucket(s) == 'placed' and J._state(s) != 'stopped')
            count('joined', lambda s: J._state(s) == 'joined')
            if count('rejected', lambda s: family_for(s) == 'client_reject'):
                stage = [s for s, _d in stages if family_for(s) == 'client_reject'][-1]
                from modules.sa_lessons import reason_for
                r = reason_for(conn, co, c['id'], stage)
                if r and r['reason_code']:
                    label = reason_label(r['reason_code'], 'client_reject')
                    x['reasons'][label] = x['reasons'].get(label, 0) + 1
                else:
                    x['no_reason'] += 1
        for cid, (c, rows) in _moves(conn, co, m['id']).items():
            shared, top = None, ''
            for h in rows:
                day, state = h['created_at'][:10], J._state(h['to_stage'])
                if mp._bucket(h['to_stage']) == 'client':
                    shared = shared or (proved.get((cid, h['id'])) or day, (cid, h['id']) in proved)
                elif shared:
                    if _answered(h['to_stage']) and inside(day):
                        if shared[0] == day and not shared[1]:
                            x['same_day'] += 1
                        else:
                            x['days'].append(max(0, M._between(shared[0], day)))
                            x['from_mail'] += shared[1]
                    shared = None
                if state != 'stopped':
                    top = 'joined' if state == 'joined' else top or 'offer'
                elif top:
                    if J._state(c['stage']) == 'stopped' and inside(day):
                        n['left_after_joining' if top == 'joined' else 'dropped_after_offer'] += 1
                    top = ''
    return n, x


def _average(days):
    return {'cases': len(days), 'average': round(sum(days) / len(days), 1) if len(days) >= MIN_CASES else NOT_ENOUGH}


def _money(conn, co, c, a, b):
    keys = {F.ckey(x) for x in c['names'] + [c['name']]} | c['keys']
    ids, other, out, pay = {m['id'] for m in c['jobs']}, set(), {'billed': 0.0, 'invoices': 0, 'received': 0.0}, []
    a, b = datetime.date.fromisoformat(a), datetime.date.fromisoformat(b)
    for i in F.load_invoices(conn, co, M._settings(conn, co)):
        named = i['client_key'] in keys or company_key(i['buyer']) in keys
        if not named and i['mandate_id'] not in ids:
            continue
        if not named:
            other.add(i['buyer'])
        if F._in(i['date'], a, b):
            out['billed'] += i['taxable']
            out['invoices'] += 1
        if i['received'] and F._in(i['received_date'], a, b):
            out['received'] += i['received']
        if i['paid'] and i['date'] and i['received_date']:
            pay.append(max(0, (i['received_date'] - i['date']).days))
    return dict(out, billed=round(out['billed']), received=round(out['received']), payment_days=_average(pay)), sorted(other)


def _n(n, one, many=''):
    return '%d %s' % (n, one if n == 1 else many or one + 's')


def _with_client(conn, co, c):
    from modules import ma_today as T
    ids = {m['id'] for m in c['jobs']}
    mine = {r[0] for r in conn.execute('SELECT id, mandate_id FROM candidates WHERE owner_id=?', (co,)) if r[1] in ids}
    now = ts()
    return ([x for x in T.with_client(conn, co, datetime.date.fromisoformat(now[:10])) if x['candidate_id'] in mine],
            [x for x in T.interviews(conn, co, now[:16].replace('T', ' '))[1] if x['candidate_id'] in mine])


@bp.route('/client-report', methods=['GET'])
@_admin
def report(conn, co):
    """Report card of one client for a month or a period, for the admin only: CVs shared, feedback days, shortlisted, selected, rejected with reasons, offers, joinings, dropouts, billed, received, payment days. Without client: the list of clients."""
    if not (request.args.get('client') or '').strip():
        return {'clients': [g[0] for g in _groups(conn, co)], 'month': ts()[:7]}
    a, b = _period(request.args)
    c = _client(conn, co, request.args['client'])
    n, x = _people(conn, co, c['jobs'], a, b)
    money, other = _money(conn, co, c, a, b)
    waiting = _with_client(conn, co, c)[0]
    notes = []
    if x['same_day']:
        notes.append('Feedback: %s moved to Shared and to the next stage on the same day. The stage was probably updated late, so they are not in the average.' % _n(x['same_day'], 'person was', 'people were'))
    if x['from_mail']:
        notes.append('Feedback: for %s the day of the client e-mail is used, not the day the stage was set.' % _n(x['from_mail'], 'person', 'people'))
    if x['undated']:
        notes.append('%s no date for the stage. They count in every period, as in the Client report.' % _n(x['undated'], 'person has', 'people have'))
    if x['moved_in']:
        notes.append('%s moved here from another job with the old stage. They count when their stage changes on this job.' % _n(x['moved_in'], 'person was', 'people were'))
    if x['moved_out']:
        notes.append('%s moved to another job. They count there, not here.' % _n(x['moved_out'], 'person was', 'people were'))
    if x['no_reason']:
        notes.append('%s without a written reason. Write it under Missing reasons.' % _n(x['no_reason'], 'rejection is', 'rejections are'))
    if other:
        notes.append('Invoices of these jobs in another name are included: %s. Finance shows them as a client of their own.' % ', '.join(other[:5]))
    notes.append('Dates are the days on which the stage was changed in the ATS. If a stage was updated late, the person counts in the later period.')
    return {'client': c['name'], 'names': c['names'], 'from': a, 'to': b, 'so_far': b == ts()[:10], 'jobs': len(c['jobs']), 'open_jobs': sum((m['status'] or 'active').lower() == 'active' for m in c['jobs']),
            'people': n, 'feedback_days': _average(x['days']), 'waiting_now': {'cvs': len(waiting), 'oldest_days': waiting[0]['days_waiting'] if waiting else None},
            'reject_reasons': [{'reason': r, 'people': k} for r, k in sorted(x['reasons'].items(), key=lambda r: (-r[1], r[0]))][:SHOW], 'few_rejections': 0 < n['rejected'] < MIN_CASES,
            'money': money, 'notes': notes, 'only_for': 'the admin, not for the client'}


# ══════════════════════════════════════════════════════════════════════════
#  The note before a call
# ══════════════════════════════════════════════════════════════════════════
def _promised(conn, co, c, today):
    """Open tasks on the client's jobs, open CRM follow-ups, and what the team wrote about the client."""
    ids = [m['id'] for m in c['jobs']]
    marks = ','.join('?' * len(ids)) or '0'
    due = lambda d: (d or '')[:10]
    tasks = [{'what': mp.clean(r['note'], 160), 'due': due(r['due_at']), 'late': bool(r['due_at']) and due(r['due_at']) < today, 'from': 'task'} for r in conn.execute(
        "SELECT note, due_at FROM reminders WHERE owner_id=? AND done=0 AND COALESCE(auto_rule,'') NOT LIKE 'ma_%%' AND mandate_id IN (%s)" % marks, [co] + ids)]
    crm = {m['crm_client_id'] for m in c['jobs'] if m['crm_client_id']} | {r['id'] for r in conn.execute('SELECT id, name FROM crm_clients WHERE company_id=?', (co,)) if company_key(r['name']) in c['keys']}
    for r in conn.execute("SELECT client_id, subject, body, due_at FROM crm_activities WHERE company_id=? AND is_active=1 AND status='open' AND activity_type IN ('followup','task','meeting','call')", (co,)):
        if r['client_id'] in crm:
            tasks.append({'what': mp.clean(r['subject'] or r['body'], 160), 'due': due(r['due_at']), 'late': bool(r['due_at']) and due(r['due_at']) < today, 'from': 'CRM'})
    notes = []
    for r in conn.execute("SELECT entity_name, client_name, title, content, tags, updated_at FROM memory_notes WHERE company_id=? AND status='active' AND scope='client' AND (COALESCE(valid_until,'')='' OR valid_until>=?) "
                          "ORDER BY importance='high' DESC, updated_at DESC, id DESC", (co, today)):
        if company_key(r['entity_name'] or r['client_name'] or '') in c['keys'] and not {'ra', 'sa'} & {str(t).lower() for t in mp._js(r['tags'], [])}:
            notes.append({'what': mp.clean(': '.join(x for x in (r['title'], r['content']) if x), 240), 'date': due(r['updated_at']), 'from': 'Memory'})
    for r in conn.execute('SELECT note, created_at FROM mandate_client_notes WHERE owner_id=? AND is_active=1 AND note NOT LIKE ? AND mandate_id IN (%s) ORDER BY id DESC LIMIT 5' % marks, [co, CHASER] + ids):
        notes.append({'what': mp.clean(r['note'], 240), 'date': due(r['created_at']), 'from': 'job note'})
    tasks = [t for t in tasks if t['what']]
    return sorted(tasks, key=lambda t: t['due'] or '9'), [x for x in notes if x['what']][:5]


def _questions(conn, co, c, jobs, waiting, interviews):
    q, today = [], ts()[:10]
    if interviews:
        i = interviews[0]
        q.append('How did the interview of %s on %s go%s?' % (i['name'], J._nice(i['at'][:10]), ', and %s' % _n(len(interviews) - 1, 'other') if len(interviews) > 1 else ''))
    late = [w for w in waiting if (w['days_waiting'] or 0) >= FEEDBACK_AFTER]
    if late:
        q.append('What is the feedback on %s, shared %d days ago%s?' % (late[0]['name'], late[0]['days_waiting'], ', and on %s' % _n(len(late) - 1, 'other CV') if len(late) > 1 else ''))
    ids = [m['id'] for m in c['jobs']]
    nodate = [r['name'] for r in conn.execute("SELECT name, stage FROM candidates WHERE owner_id=? AND COALESCE(joining_date,'')='' AND mandate_id IN (%s) ORDER BY id DESC" % (','.join('?' * len(ids)) or '0'), [co] + ids)
              if J._state(r['stage']) == 'active']
    if nodate:
        q.append('What is the joining date of %s?' % ' and '.join(nodate[:2]))
    quiet = [j for j in jobs if (j['days_without_movement'] or 0) >= QUIET_AFTER]
    if quiet:
        q.append('Is %s still open? The last movement in the ATS was %d days ago.' % (quiet[0]['role'], quiet[0]['days_without_movement']))
    x = _people(conn, co, c['jobs'], mp._plus(-90, today), today)[1]
    known = sum(x['reasons'].values())
    if known >= MIN_CASES:                                      # a pattern: enough written reasons, and one of them stands out
        r, k = max(x['reasons'].items(), key=lambda r: r[1])
        if k * 10 >= known * 4:
            q.append('%d of the %d rejections with a written reason in the last 90 days were for "%s". Should we change what we look for?' % (k, known, r))
    if any(M.Terms(conn, co, M._settings(conn, co)).saved(c['name'])[k] is None for k in ('payment_days', 'guarantee_days')):
        q.append('What are the agreed payment days and the guarantee period? They are not saved in the ATS.')
    return q[:QUESTIONS]


@bp.route('/call-note', methods=['GET'])
@_admin
def call_note(conn, co):
    """Short note before a call with a client contact: open jobs, CVs waiting for feedback, interviews without a result, open tasks and what was promised, client limits, up to 5 questions. For the admin only."""
    c, today = _client(conn, co, request.args.get('client')), ts()[:10]
    live = [m['id'] for m in c['jobs'] if (m['status'] or 'active').lower() == 'active']
    pulse, place = job_pulse.build(conn, co, live)[0] if live else {}, {m['id']: (m['location'] or '').strip() for m in c['jobs']}
    jobs = sorted(({'mandate_id': j['id'], 'role': j['role'] or '', 'location': place.get(j['id'], ''), 'days_without_movement': j['stalled_days'], 'whose_move': {'us': 'us', 'client': 'client', 'candidate': 'candidate'}.get(j['ball']['who'], ''),
                    'contact': (j.get('spoc') or {}).get('name') or ''} for j in pulse.values()), key=lambda j: -(j['days_without_movement'] or 0))
    waiting, interviews = _with_client(conn, co, c)
    tasks, notes = _promised(conn, co, c, today)
    lists = {'jobs': jobs, 'waiting': waiting, 'interviews_without_result': interviews, 'open_tasks': tasks}
    return dict({k: v[:SHOW] for k, v in lists.items()}, client=c['name'], as_of=today, total={k: len(v) for k, v in lists.items()}, written_notes=notes, limits=L.lines(conn, co, c['name']),
                questions=_questions(conn, co, c, jobs, waiting, interviews), only_for='the admin, not for the client')


def month_ready(conn, co, last_run):
    """For the first daily read of a month: last month and the clients that had movement. Never raises."""
    try:
        today = ts()[:10]
        if last_run and last_run[:7] >= today[:7]:
            return None
        month = mp._plus(-1, today[:8] + '01')[:7]
        moved = {company_key(r[0] or '') for r in conn.execute("SELECT DISTINCT m.client FROM stage_history h JOIN candidates c ON c.id=h.candidate_id JOIN mandates m ON m.id=c.mandate_id AND m.owner_id=c.owner_id "
                                                               "WHERE c.owner_id=? AND h.created_at>=? AND h.created_at<?", (co, month + '-01', today[:8] + '01'))}
        names = [g[0] for g in _groups(conn, co) if g[1] & moved]
        return {'month': month, 'clients': names[:SHOW], 'more': max(0, len(names) - SHOW)} if names else None
    except Exception as e:
        print('[ma] monthly client reports not in the daily read: %s: %s' % (type(e).__name__, e))
        return None
