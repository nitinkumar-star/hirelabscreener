"""
Memory Agent: missing data and the agent's own report card (MA, Wave 3B).
Company admins only, read-only, no AI, no table.

  GET /api/ma/missing       ?view=joining|contacts|interviews|reasons &offset=      25 per page
                            without view: how many of each, and the first FIRST rows
  GET /api/ma/report-card   ?month=2026-12  or  &from= &to=

The lists are those of the other screens:
  interviews   ma_today.interviews, as in the daily read
  reasons      sa_reasons.missing, as on Missing reasons
"""

import datetime

from flask import Blueprint, request

from modules import ma_client_report as CR, ma_joining as J, ma_points as mp
from modules.ra_search import Bad, _admin, _int
from modules.shared import ts

bp = Blueprint('ma_missing', __name__, url_prefix='/api/ma')

VIEWS, FIRST, SATURDAY = ('joining', 'contacts', 'interviews', 'reasons'), 5, 5


def _joining(conn, co):
    """Offer accepted, not joined yet, and no joining date."""
    rows = [r for r in conn.execute("SELECT c.id, c.name, c.stage, c.mandate_id, c.created_at, m.role, m.client FROM candidates c LEFT JOIN mandates m ON m.id=c.mandate_id AND m.owner_id=c.owner_id "
                                    "WHERE c.owner_id=? AND TRIM(COALESCE(c.joining_date,''))='' ORDER BY c.id DESC", (co,)) if J._state(r['stage']) == 'active']
    out = [{'candidate_id': r['id'], 'mandate_id': r['mandate_id'], 'name': r['name'] or '', 'job': mp._job_name(r), 'stage': r['stage'], 'since': (J._offer_at(conn, r) or r['created_at'] or '')[:10]} for r in rows]
    return sorted(out, key=lambda x: x['since'])


def _contacts(conn, co):
    """Active jobs without a client contact, or with one that was removed from the CRM."""
    return [{'mandate_id': r['id'], 'job': mp._job_name(r), 'why': 'the contact was removed from the CRM' if r['spoc_contact_id'] else ''} for r in conn.execute(
        "SELECT m.id, m.role, m.client, m.spoc_contact_id FROM mandates m WHERE m.owner_id=? AND LOWER(COALESCE(NULLIF(m.status,''),'active'))='active' "
        "AND NOT EXISTS (SELECT 1 FROM crm_contacts k WHERE k.id=m.spoc_contact_id AND k.company_id=m.owner_id AND COALESCE(k.is_active,1)=1) ORDER BY m.id DESC", (co,))]


def _interviews(conn, co):
    from modules import ma_today
    past = ma_today.interviews(conn, co, ts()[:16].replace('T', ' '))[1]
    job = {r[0]: r[1] for r in conn.execute('SELECT id, mandate_id FROM candidates WHERE owner_id=?', (co,))} if past else {}
    return [dict(x, mandate_id=job.get(x['candidate_id'])) for x in past]


def _reasons(conn, co):
    from modules.sa_reasons import missing
    return [{'candidate_id': r['id'], 'mandate_id': r['mandate_id'], 'name': r['name'], 'job': r['job'], 'stage': r['stage'], 'since': (r['at'] or '')[:10]} for r in missing(conn, co)]


LISTS = {'joining': _joining, 'contacts': _contacts, 'interviews': _interviews, 'reasons': _reasons}


@bp.route('/missing', methods=['GET'])
@_admin
def missing_data(conn, co):
    """Missing data: people at Offer without a joining date, active jobs without a client contact, past interviews without a result, rejections without a written reason (last 6 months). ?view=joining|contacts|interviews|reasons, 25 per page; without view the counts and the first 5 of each."""
    view, offset = (request.args.get('view') or '').strip(), max(0, _int(request.args.get('offset')))
    if view and view not in VIEWS:
        raise Bad('view must be joining, contacts, interviews or reasons.')
    rows = {k: f(conn, co) for k, f in LISTS.items()}
    d = {'counts': {k: len(v) for k, v in rows.items()}, 'as_of': ts()}
    if not view:
        return dict(d, first={k: v[:FIRST] for k, v in rows.items()})
    end = offset + mp.PAGE
    return dict(d, view=view, rows=rows[view][offset:end], total=len(rows[view]), next_offset=end if end < len(rows[view]) else None)


def reasons_week(conn, co, last_run):
    """For the first daily read since Saturday: how many reasons are missing. Never raises."""
    try:
        today = datetime.date.fromisoformat(ts()[:10])
        saturday = today - datetime.timedelta(days=(today.weekday() - SATURDAY) % 7)
        if last_run and last_run[:10] >= saturday.isoformat():
            return None
        rows, jobs = _reasons(conn, co), {}
        for r in rows:
            jobs[r['job']] = jobs.get(r['job'], 0) + 1
        return {'people': len(rows), 'by_job': [{'job': j, 'people': n} for j, n in sorted(jobs.items(), key=lambda x: (-x[1], x[0]))[:FIRST]]} if rows else None
    except Exception as e:
        print('[ma] missing reasons not in the daily read: %s: %s' % (type(e).__name__, e))
        return None


# ══════════════════════════════════════════════════════════════════════════
#  Report card of the Memory Agent
# ══════════════════════════════════════════════════════════════════════════
def _outcome(conn, co, p):
    """What became of a point. An undone change was a yes first, although its status is No now."""
    if p['undone_at']:
        return 'undone'
    return {'Done': 'yes', 'Approved': 'yes', 'No': 'no', 'Later': 'later', 'Waiting': 'waiting'}.get(mp.state(conn, co, p)[0], 'out_of_date')


def _share(yes, answered):
    return round(100 * yes / answered) if answered >= CR.MIN_CASES else CR.NOT_ENOUGH


@bp.route('/report-card', methods=['GET'])
@_admin
def report_card(conn, co):
    """Report card of the Memory Agent for a month or a period: points raised, your yes and no, waiting, out of date, and changes that were undone, in all and by type."""
    a, b = CR._period(request.args)
    zero = lambda: dict.fromkeys(('raised', 'yes', 'no', 'undone', 'later', 'waiting', 'out_of_date'), 0)
    total, types, to_do, undone = zero(), {}, 0, []
    for p in conn.execute('SELECT * FROM ma_points WHERE company_id=? AND substr(created_at,1,10) BETWEEN ? AND ? ORDER BY id DESC', (co, a, b)).fetchall():
        o = _outcome(conn, co, p)
        t = types.setdefault(mp.TYPES.get(p['type'], p['type']), zero())
        for x in (total, t):
            x['raised'] += 1
            x['yes'] += o in ('yes', 'undone')
            if o != 'yes':
                x[o] += 1
        to_do += p['status'] == 'Approved'
        if o == 'undone' and len(undone) < CR.SHOW:
            undone.append({'number': mp.label(p['number']), 'text': p['text'], 'undone_on': p['undone_at'][:10]})
    for x in [total] + list(types.values()):
        x['yes_percent'] = _share(x['yes'], x['yes'] + x['no'])
    runs = conn.execute('SELECT COUNT(DISTINCT substr(as_of,1,10)) FROM ma_runs WHERE company_id=? AND substr(as_of,1,10) BETWEEN ? AND ?', (co, a, b)).fetchone()[0]
    return {'from': a, 'to': b, 'so_far': b == ts()[:10], 'total': total, 'yes_still_to_do': to_do, 'days_read': runs, 'undone': undone,
            'by_type': [dict(v, type=k) for k, v in sorted(types.items(), key=lambda x: (-x[1]['raised'], x[0]))],
            'notes': ['Points count in the period in which they were raised, with the answer they have now.', 'An undone change counts as a yes and as undone.']}
