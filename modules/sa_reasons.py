"""
Missing reasons and stage changes (Screening Agent, Wave 3A)

A person who was rejected, is not suitable or said no teaches nothing without a
written reason. This lists them. The reason itself is saved by the existing
POST /api/candidates/<id>/reasons.

Routes
  GET /api/sa/missing-reasons   ?mandate_id= &recruiter= &older=1 &offset=
        a company admin sees all, a recruiter only the jobs assigned to them, a freelancer nothing
  GET /api/sa/stage-changes     ?since=YYYY-MM-DD &mandate_id= &offset=          company admins only
"""

import datetime
import re

from flask import Blueprint, jsonify, request

from modules.insight_capture import FAMILY_STAGES, _fl_block, family_for, reason_label
from modules.ra_notes import _name, job
from modules.ra_search import Bad, _admin, _int
from modules.shared import effective_company_id, get_db, is_company_admin, login_required, real_user_id, ts

bp = Blueprint('sa_reasons', __name__, url_prefix='/api/sa')

MONTHS_DAYS, PAGE = 183, 25
STAGES = sorted(s for l in FAMILY_STAGES.values() for s in l)


def _since():
    return (datetime.datetime.strptime(ts()[:10], '%Y-%m-%d') - datetime.timedelta(days=MONTHS_DAYS)).strftime('%Y-%m-%d')


def missing(conn, co, only=None, older=False):
    """People in a negative stage without a reason written since they came there, newest first. only: allowed job ids."""
    rows = conn.execute(
        "SELECT * FROM (SELECT c.id, c.name, c.company, c.designation, c.stage, c.mandate_id, c.created_at, m.role, m.client, "
        "(SELECT h.id FROM stage_history h WHERE h.candidate_id=c.id AND LOWER(TRIM(h.to_stage))=LOWER(TRIM(c.stage)) AND COALESCE(h.from_stage,'')<>h.to_stage ORDER BY h.id DESC LIMIT 1) AS hid, "
        "(SELECT MAX(r.created_at) FROM candidate_reasons r WHERE r.owner_id=c.owner_id AND r.candidate_id=c.id AND LOWER(TRIM(r.stage))=LOWER(TRIM(c.stage))) AS said "
        "FROM candidates c JOIN mandates m ON m.id=c.mandate_id AND m.owner_id=c.owner_id WHERE c.owner_id=? AND LOWER(TRIM(c.stage)) IN (%s)) x "
        "LEFT JOIN (SELECT id AS h_id, actor_id, created_at AS moved FROM stage_history) h ON h.h_id=x.hid" % ','.join('?' * len(STAGES)), [co] + STAGES).fetchall()
    first, out = _since(), []
    for r in rows:
        at = r['moved'] or r['created_at'] or ''
        if r['said'] and r['said'][:16] >= at[:16]:                    # the move and its reason are saved a moment apart
            continue
        if (only is not None and r['mandate_id'] not in only) or (at[:10] < first) != older:
            continue
        out.append(dict(id=r['id'], name=r['name'] or '', company=r['company'] or '', title=r['designation'] or '', stage=r['stage'], mandate_id=r['mandate_id'],
                        job=', '.join(x for x in (r['role'], r['client']) if x), user_id=r['actor_id'] or 0, at=at))
    return sorted(out, key=lambda x: (x['at'], x['id']), reverse=True)


@bp.route('/missing-reasons', methods=['GET'])
@login_required
def missing_reasons():
    """Rejected, unsuitable or not-interested people without a written reason, by job and recruiter. A recruiter gets only their jobs."""
    blocked = _fl_block()
    if blocked:
        return blocked
    conn = get_db()
    try:
        co, a, only = effective_company_id(), request.args, None
        if not is_company_admin():
            from modules.access import user_mandate_ids
            only = user_mandate_ids(conn, int(real_user_id() or 0), co)
        rows = missing(conn, co, only, a.get('older') == '1')
        jobs, users = {}, {}
        for r in rows:
            jobs.setdefault(r['mandate_id'], [r['job'], 0])[1] += 1
            users[r['user_id']] = users.get(r['user_id'], 0) + 1
        who = {u: _name(conn, u) or 'Not known' for u in users}
        total_all = len(rows)
        if a.get('mandate_id'):
            rows = [r for r in rows if r['mandate_id'] == _int(a['mandate_id'])]
        if a.get('recruiter'):
            rows = [r for r in rows if r['user_id'] == _int(a['recruiter'])]
        offset = max(0, _int(a.get('offset')))
        return jsonify({'ok': True, 'people': [dict(r, recruiter=who[r['user_id']]) for r in rows[offset:offset + PAGE]], 'total': len(rows), 'total_all': total_all,
                        'next_offset': offset + PAGE if offset + PAGE < len(rows) else None, 'since': _since(),
                        'by_job': [{'mandate_id': k, 'job': v[0], 'count': v[1]} for k, v in sorted(jobs.items(), key=lambda x: -x[1][1])],
                        'by_recruiter': [{'user_id': k, 'recruiter': who[k], 'count': v} for k, v in sorted(users.items(), key=lambda x: -x[1])]})
    finally:
        conn.close()


@bp.route('/stage-changes', methods=['GET'])
@_admin
def stage_changes(conn, co):
    """Stage changes since a date with the written reason, for lessons. Oldest first."""
    from modules.naukri_screen import redact
    from modules.sa_lessons import NOT_PROOF, reason_for
    a = request.args
    since, mid, offset = (a.get('since') or '').strip(), _int(a.get('mandate_id')), max(0, _int(a.get('offset')))
    if not re.match(r'^\d{4}-\d{2}-\d{2}(T[\d:]+)?$', since):
        raise Bad('since is required: a date such as 2026-12-01.')
    where, v = '', [co, since]
    if mid:
        job(conn, co, mid)
        where, v = ' AND c.mandate_id=?', v + [mid]
    base = ("FROM stage_history h JOIN candidates c ON c.id=h.candidate_id LEFT JOIN mandates m ON m.id=c.mandate_id AND m.owner_id=c.owner_id "
            "WHERE c.owner_id=? AND h.created_at>=? AND COALESCE(h.from_stage,'')<>h.to_stage AND COALESCE(h.note,'') NOT LIKE 'Moved from \"%'" + where)
    total = conn.execute('SELECT COUNT(*) ' + base, v).fetchone()[0]
    out = []
    for r in conn.execute('SELECT h.id AS hid, h.from_stage, h.to_stage, h.created_at, c.id, c.name, c.company, c.designation, c.stage, c.mandate_id, m.role, m.client ' + base +
                          ' ORDER BY h.id LIMIT ? OFFSET ?', v + [PAGE, offset]).fetchall():
        x = {'candidate_id': r['id'], 'name': r['name'], 'title': r['designation'] or '', 'company': r['company'] or '', 'mandate_id': r['mandate_id'],
             'job': ', '.join(y for y in (r['role'], r['client']) if y), 'from': r['from_stage'] or '', 'to': r['to_stage'], 'at': r['created_at'], 'stage_now': r['stage'] or ''}
        fam = family_for(r['to_stage'])
        if fam:
            w = reason_for(conn, co, r['id'], r['to_stage'])
            x['reason'] = ': '.join(y for y in (reason_label(w['reason_code'], fam), redact(w['detail'] or '')[:160], redact(w['client_feedback'] or '')[:240]) if y) if w else 'NO REASON WRITTEN: not usable as proof'
            x['says_something_about_company_or_title'] = bool(w) and w['reason_code'] not in NOT_PROOF
        out.append(x)
    return {'changes': out, 'total': total, 'next_offset': offset + PAGE if offset + PAGE < total else None, 'read_at': ts()}
