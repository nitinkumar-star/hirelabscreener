"""
Memory Agent: the daily read (MA, Wave 1A). Company admins only, read-only, no AI.

  GET /api/ma/today    at most MAX_CHARS characters, as the connector sends it

as_of is the time of this read. Claude sends it back with its points
(run_as_of), and only then the next read starts from there: a run that stops
half way loses no e-mail.
"""

import datetime
import json

from flask import Blueprint

from modules import job_pulse, ma_client_report, ma_joining, ma_missing, ma_money, ma_points as mp
from modules.ra_search import _admin
from modules.shared import ts

bp = Blueprint('ma_today', __name__, url_prefix='/api/ma')

MAX_CHARS = 12000
MOVE = {'us': 'us', 'client': 'client', 'candidate': 'candidate'}
# lists get shorter from the end, the least urgent list first; 'waiting' always keeps the 7 points of one message
CUT = (('jobs', 0), ('interviews_without_result', 5), ('with_client', 5), ('approved_to_do', 3), ('money', 10), ('joinings', 10), ('waiting', 7), ('interviews_today', 10),
       ('interviews_without_result', 0), ('with_client', 0), ('approved_to_do', 0), ('money', 0), ('joinings', 0))


def _size(d):
    return len(json.dumps(dict(d, ok=True), ensure_ascii=False, indent=2))


def _days(at, today):
    try:
        return max(0, (today - datetime.date.fromisoformat(str(at)[:10])).days)
    except ValueError:
        return None


def with_client(conn, co, today):
    """People whose stage says the client has the CV. The date is the real one when an approved point proved it, else the day the stage was set."""
    rows = [r for r in conn.execute("SELECT c.id, c.name, c.stage, c.created_at, m.role, m.client, "
                                    "(SELECT MAX(h.id) FROM stage_history h WHERE h.candidate_id=c.id AND COALESCE(h.to_stage,'')<>'' AND COALESCE(h.from_stage,'')<>h.to_stage) AS move "
                                    "FROM candidates c JOIN mandates m ON m.id=c.mandate_id AND m.owner_id=c.owner_id WHERE c.owner_id=? AND LOWER(COALESCE(NULLIF(m.status,''),'active'))='active' "
                                    "AND (LOWER(c.stage) LIKE '%shared%' OR LOWER(c.stage) LIKE '%submitted%')", (co,)).fetchall() if mp._bucket(r['stage']) == 'client']
    proved = {}
    for p in conn.execute("SELECT candidate_id, result, proofs FROM ma_points WHERE company_id=? AND action='stage' AND status='Done'", (co,)):
        first = min([x['date'] for x in mp._js(p['proofs'], []) if x.get('source') == 'email'] or [''])
        if first:
            proved[(p['candidate_id'], mp._js(p['result'], {}).get('move'))] = first
    out = []
    for r in rows:
        at = conn.execute('SELECT created_at FROM stage_history WHERE id=?', (r['move'],)).fetchone()['created_at'] if r['move'] else r['created_at']
        real = proved.get((r['id'], r['move']))
        out.append(dict({'candidate_id': r['id'], 'name': r['name'] or '', 'job': mp._job_name(r), 'shared': (real or at or '')[:10], 'days_waiting': _days(real or at, today)},
                        **({'date_from': 'e-mail'} if real else {})))
    return sorted(out, key=lambda x: -(x['days_waiting'] or 0))


def interviews(conn, co, now):
    """(today, past ones without a result, newest first)."""
    rows = conn.execute("SELECT i.id, i.candidate_id, i.round_name, i.scheduled_at, i.result, c.name, m.role, m.client FROM interviews i JOIN candidates c ON c.id=i.candidate_id AND c.owner_id=? "
                        "LEFT JOIN mandates m ON m.id=c.mandate_id WHERE COALESCE(i.status,'scheduled') NOT IN ('cancelled','canceled','no_show') AND COALESCE(i.scheduled_at,'')<>'' ORDER BY i.scheduled_at DESC", (co,)).fetchall()
    today, past = [], []
    for r in rows:
        at = r['scheduled_at'][:16].replace('T', ' ')
        x = {'interview_id': r['id'], 'candidate_id': r['candidate_id'], 'name': r['name'] or '', 'job': mp._job_name(r), 'round': r['round_name'] or '', 'at': at}
        if at[:10] == now[:10]:
            today.append(x)
        elif at < now and (r['result'] or '') in ('', 'pending'):
            past.append(x)
    return today[::-1], past


@bp.route('/today', methods=['GET'])
@_admin
def today(conn, co):
    """Daily read of the Memory Agent: points waiting, people with the client, interviews, active jobs with days without movement and whose move it is. At most 12,000 characters."""
    as_of = ts()
    day, last = datetime.date.fromisoformat(as_of[:10]), mp.last_run(conn, co)
    mids = [r[0] for r in conn.execute("SELECT id FROM mandates WHERE owner_id=? AND LOWER(COALESCE(NULLIF(status,''),'active'))='active'", (co,))]
    pulse, _focus = job_pulse.build(conn, co, mids)
    jobs = sorted(({'mandate_id': j['id'], 'job': mp._job_name(j), 'days_without_movement': j['stalled_days'], 'whose_move': MOVE.get(j['ball']['who'], ''), 'why': j['ball']['label'].split(' · ', 1)[-1]}
                   for j in pulse.values()), key=lambda j: -(j['days_without_movement'] or 0))
    iv_today, iv_past = interviews(conn, co, as_of[:16].replace('T', ' '))
    todo = conn.execute("SELECT * FROM ma_points WHERE company_id=? AND status='Approved' ORDER BY id", (co,)).fetchall()
    calls, joinings = ma_joining.for_today(conn, co)
    d = {'as_of': as_of, 'read_from': last or mp._plus(-7) + 'T00:00:00', 'first_run': not last,
         'waiting': [mp.out(conn, co, p, False) for p in mp.waiting(conn, co)], 'approved_to_do': [{k: v for k, v in mp.out(conn, co, p, False).items() if k in ('number', 'name', 'job', 'text')} for p in todo],
         'interviews_today': iv_today, 'interviews_without_result': iv_past, 'with_client': with_client(conn, co, day), 'jobs': jobs,
         'joining_calls': calls, 'joinings': joinings, 'money': ma_money.for_today(conn, co),
         'note': 'Show the days only. A job is not stalled or closed until the admin says so.'}
    ready = ma_client_report.month_ready(conn, co, last)
    if ready:
        d['client_reports_ready'] = ready
    week = ma_missing.reasons_week(conn, co, last)
    if week:
        d['missing_reasons_this_week'] = week
    total = {k: len(d[k]) for k in ('waiting', 'approved_to_do', 'interviews_today', 'interviews_without_result', 'with_client', 'jobs', 'joinings', 'money')}
    d['total'], d['left_out'] = total, {}
    for k, keep in CUT:
        while _size(d) > MAX_CHARS and len(d[k]) > keep:
            d[k] = d[k][:max(keep, len(d[k]) - max(1, len(d[k]) // 10))]
            d['left_out'][k] = total[k] - len(d[k])
    return d
