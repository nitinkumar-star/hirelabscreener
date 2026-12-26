"""
RA tab of a job and RA Desk (Research Agent, Wave 3A). Company admins only.
  GET /api/ra/mandate/<id>/overview   what the top of the RA tab shows
  GET /api/ra/desk                    what waits for approval, all positions, families (?offset= &q=)
  GET /api/ra/families/<id>/rules     the rule book of one family, and its jobs
  GET /ra-desk-ui.js                  the screens
"""

import json
import os

from flask import Blueprint, Response, request

from modules import ra_coverage as cov
from modules.ra_notes import _memory, _name, job, next_action
from modules.ra_search import Bad, _admin, _int, active

bp = Blueprint('ra_desk', __name__, url_prefix='/api/ra')
pages = Blueprint('ra_desk_ui', __name__)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE = 20


def _family(conn, co, mid):
    return conn.execute('SELECT f.id, f.name FROM ra_job_family j JOIN ra_families f ON f.id=j.family_id AND f.company_id=j.company_id '
                        'WHERE j.mandate_id=? AND j.company_id=?', (mid, co)).fetchone()


@bp.route('/mandate/<int:mid>/overview', methods=['GET'])
@_admin
def overview(conn, co, mid):
    """RA tab of one mandate: next action, family and coverage in numbers."""
    m = job(conn, co, mid)
    f = _family(conn, co, mid)
    a = active(conn, co, mid)
    return {'mandate_id': mid, 'role': m['role'], 'client': m['client'], 'family': f['name'] if f else '', 'family_id': f['id'] if f else 0,
            'active_string': {'number': a['number'], 'status': a['status'], 'text': a['text']} if a else None,
            'next_actions': next_action(conn, co, mid, 6)}


@bp.route('/desk', methods=['GET'])
@_admin
def desk(conn, co):
    """RA Desk: everything that waits for the admin's approval, all active positions, and the families."""
    where = "m.owner_id=? AND LOWER(COALESCE(NULLIF(m.status,''),'active'))='active'"
    args, q = [co], (request.args.get('q') or '').strip().lower()
    if q:
        where += " AND instr(LOWER(COALESCE(m.role,'')||' '||COALESCE(m.client,'')), ?)>0"
        args.append(q)
    offset = max(0, _int(request.args.get('offset')))
    total = conn.execute('SELECT COUNT(*) FROM mandates m WHERE ' + where, args).fetchone()[0]
    # jobs RA worked on come first, the latest on top
    rows = conn.execute(
        'SELECT m.id, m.role, m.client, m.location, MAX(COALESCE((SELECT MAX(created_at) FROM ra_next_actions x WHERE x.company_id=m.owner_id AND x.mandate_id=m.id),\'\'),'
        'COALESCE((SELECT MAX(created_at) FROM ra_strings x WHERE x.company_id=m.owner_id AND x.mandate_id=m.id),\'\'),'
        'COALESCE((SELECT MAX(created_at) FROM ra_notes x WHERE x.company_id=m.owner_id AND x.mandate_id=m.id),\'\')) AS last_work '
        'FROM mandates m WHERE ' + where + ' ORDER BY last_work DESC, m.id DESC LIMIT ? OFFSET ?', args + [PAGE, offset]).fetchall()
    jobs = []
    for m in rows:
        f, a, nx = _family(conn, co, m['id']), active(conn, co, m['id']), next_action(conn, co, m['id'])
        st = {r[0] for r in conn.execute("SELECT DISTINCT status FROM ra_notes WHERE company_id=? AND mandate_id=? AND status IN ('draft','approved')", (co, m['id']))}
        jobs.append({'id': m['id'], 'role': m['role'], 'client': m['client'], 'location': m['location'], 'family': f['name'] if f else '',
                     'note': 'draft' if 'draft' in st else 'approved' if st else '', 'active_string': a['number'] if a else '',
                     'string_status': a['status'] if a else '', 'next_action': nx[0]['text'] if nx else '', 'next_at': nx[0]['at'] if nx else '', 'last_work': m['last_work']})
    J = ' JOIN mandates m ON m.id=x.mandate_id AND m.owner_id=x.company_id '
    wait = [dict(kind='note', id=r['id'], mandate_id=r['mandate_id'], job='%s, %s' % (r['role'], r['client']), title='Research note, version %d' % r['version'],
                 by=_name(conn, r['created_by']), via=r['created_via'], at=r['created_at'], note=json.loads(r['body']))
            for r in conn.execute('SELECT x.*, m.role, m.client FROM ra_notes x' + J + "WHERE x.company_id=? AND x.status='draft' ORDER BY x.id DESC LIMIT 30", (co,)).fetchall()]
    wait += [dict(kind='string', id=r['id'], mandate_id=r['mandate_id'], job='%s, %s' % (r['role'], r['client']), title='Search string ' + r['number'],
                  by=_name(conn, r['created_by']), via=r['created_via'], at=r['created_at'], text=r['text'], filters=r['filters'], reason=r['reason'])
             for r in conn.execute("SELECT x.* FROM ra_strings x WHERE x.company_id=? AND x.status='Draft' ORDER BY x.id DESC LIMIT 30", (co,)).fetchall()]
    for r in conn.execute("SELECT x.*, m.role, m.client, f.name AS family, o.text AS old_text FROM ra_rules x LEFT JOIN mandates m ON m.id=x.mandate_id AND m.owner_id=x.company_id "
                          "LEFT JOIN ra_families f ON f.id=x.family_id AND f.company_id=x.company_id LEFT JOIN ra_rules o ON o.id=x.replaces AND o.company_id=x.company_id "
                          "WHERE x.company_id=? AND x.status='suggested' ORDER BY x.id DESC LIMIT 60", (co,)).fetchall():
        wait.append(dict(kind='rule', id=r['id'], mandate_id=r['mandate_id'], title='Screening rule', by=_name(conn, r['created_by']), via=r['created_via'], at=r['created_at'],
                         job='%s, %s' % (r['role'], r['client']) if r['level'] == 'position' else 'Family: %s' % r['family'] if r['level'] == 'family' else 'All positions',
                         text=r['text'], old_text=r['old_text'] or '', reason=r['reason']))
    wait.sort(key=lambda x: x['at'], reverse=True)
    fams = []
    for f in conn.execute('SELECT id, code, name FROM ra_families WHERE company_id=? ORDER BY name', (co,)).fetchall():
        s = cov.summary(cov.sheet(conn, co, f['id'])).values()
        fams.append({'id': f['id'], 'name': f['name'], 'code': f['code'],
                     'jobs': conn.execute('SELECT COUNT(*) FROM ra_job_family WHERE company_id=? AND family_id=?', (co, f['id'])).fetchone()[0],
                     'rules': conn.execute("SELECT COUNT(*) FROM ra_rules WHERE company_id=? AND family_id=? AND level='family' AND status='active'", (co, f['id'])).fetchone()[0],
                     'listed': sum(x['listed'] for x in s), 'tried': sum(x['tried'] for x in s)})
    return {'waiting': wait, 'jobs': jobs, 'total': total, 'next_offset': offset + PAGE if offset + PAGE < total else None,
            'families': fams, 'memory_notes': len(_memory(conn, co))}


@bp.route('/families/<int:fid>/rules', methods=['GET'])
@_admin
def family_rules(conn, co, fid):
    """Rule book of one family, and the jobs that use it."""
    f = conn.execute('SELECT name FROM ra_families WHERE id=? AND company_id=?', (fid, co)).fetchone()
    if not f:
        raise Bad('Family not found.', 404)
    return {'family': f['name'],
            'rules': [dict(r) for r in conn.execute("SELECT id, text, status FROM ra_rules WHERE company_id=? AND family_id=? AND level='family' "
                                                    "AND status IN ('active','off') ORDER BY status, id", (co, fid))],
            'jobs': [dict(r) for r in conn.execute('SELECT m.id, m.role, m.client FROM ra_job_family j JOIN mandates m ON m.id=j.mandate_id AND m.owner_id=j.company_id '
                                                   'WHERE j.company_id=? AND j.family_id=? ORDER BY m.id DESC LIMIT 50', (co, fid))]}


@pages.route('/ra-desk-ui.js')
def ra_desk_ui_js():
    with open(os.path.join(ROOT, 'ra-desk-ui.js'), encoding='utf-8') as fh:
        return Response(fh.read(), mimetype='application/javascript', headers={'Cache-Control': 'no-cache'})
