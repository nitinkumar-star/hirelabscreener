"""
"RA suggested" people on Matching Candidates (Research Agent, Wave 4B)

RA marks a person who is in the ATS already and writes one line of reason. The
recruiter of the job sees the person at the top of Matching Candidates and
chooses "Add to job" or "Not a fit". RA never adds anyone, and a mark changes no
score.

  open     waits for the recruiter
  added    the recruiter added the person to the job
  not_fit  the recruiter said no (an Undo opens it again)
  removed  RA or the admin took the mark away
Nothing is deleted: the reason stays readable in the RA tab, and after "Add to
job" also in the person's history.

Routes (company admins only)
  GET  /api/ra/mandate/<id>/suggestions          open and earlier ones
  POST /api/ra/mandate/<id>/suggestions          {"candidate_id", "reason"}
  POST /api/ra/mandate/<id>/suggestions/remove   {"candidate_id"}
Recruiters see and answer the marks of their own jobs through modules/matching.py
(/api/match/mandate/<id>/candidates and /suggestion/<id>), for people they may see anyway.
"""

from flask import Blueprint

from modules import register_migration
from modules.ra_notes import _name, job
from modules.ra_search import Bad, _admin, _body, _int, _lock, _via
from modules.shared import real_user_id, ts

bp = Blueprint('ra_suggest', __name__, url_prefix='/api/ra')

MAX_OPEN, MIN_REASON, MAX_REASON = 10, 10, 200


@register_migration
def migrate(conn):
    for sql in (
        '''CREATE TABLE IF NOT EXISTS ra_suggestions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, mandate_id INTEGER NOT NULL,
            candidate_id INTEGER NOT NULL, person_key INTEGER NOT NULL, reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
            created_by INTEGER DEFAULT 0, created_via TEXT DEFAULT '', created_at TEXT DEFAULT '',
            decided_by INTEGER DEFAULT 0, decided_at TEXT DEFAULT '', decided_reason TEXT DEFAULT ''
        )''',
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_ra_suggest_open ON ra_suggestions(company_id, mandate_id, person_key) WHERE status='open'",
        'CREATE INDEX IF NOT EXISTS idx_ra_suggest_job ON ra_suggestions(company_id, mandate_id, status)',
    ):
        conn.execute(sql)
    conn.commit()


# ══════════════════════════════════════════════════════════════════════════
#  Used by modules/matching.py. A failure here must never stop the matching.
# ══════════════════════════════════════════════════════════════════════════
def marks(conn, co, mid, status='open'):
    """{candidate id or person key: {'id', 'reason', 'at'}} of the suggestions with this status."""
    out = {}
    try:
        for r in conn.execute("SELECT * FROM ra_suggestions WHERE company_id=? AND mandate_id=? AND status=? ORDER BY id", (co, mid, status)):
            out[r['candidate_id']] = out[r['person_key']] = {'id': r['id'], 'reason': r['reason'], 'at': r['created_at']}
    except Exception as e:
        print('[ra-suggest] marks not read: %s: %s' % (type(e).__name__, e))
    return out


def decide(conn, co, mid, src, status, why=''):
    """The recruiter decided about the person `src` (id, copied_from). Returns RA's reason or ''. The caller commits."""
    was = 'not_fit' if status == 'open' else 'open'
    key = int(src['copied_from'] or 0) or int(src['id'])
    try:
        r = conn.execute('SELECT id, reason FROM ra_suggestions WHERE company_id=? AND mandate_id=? AND status=? AND (person_key=? OR candidate_id=?) ORDER BY id DESC LIMIT 1',
                         (co, mid, was, key, src['id'])).fetchone()
        if not r:
            return ''
        back = status == 'open'
        conn.execute('UPDATE ra_suggestions SET status=?, decided_by=?, decided_at=?, decided_reason=? WHERE id=?',
                     (status, 0 if back else int(real_user_id() or 0), '' if back else ts(), why[:300], r['id']))
        return r['reason']
    except Exception as e:
        print('[ra-suggest] decision not saved: %s: %s' % (type(e).__name__, e))
        return ''


# ══════════════════════════════════════════════════════════════════════════
#  Rules
# ══════════════════════════════════════════════════════════════════════════
def _person(conn, co, cid):
    """(record, all keys, all phones) of a person, over all their records."""
    from modules.matching import _digits, _person_key
    r = conn.execute('SELECT id, name, copied_from, phone, mandate_id FROM candidates WHERE id=? AND owner_id=?', (cid, co)).fetchone()
    if not r:
        raise Bad('This person is not in your ATS. Only people who are in the ATS can be suggested.', 404)
    key = _person_key(r)
    rows = conn.execute('SELECT id, phone FROM candidates WHERE owner_id=? AND (id=? OR copied_from=?)', (co, key, key)).fetchall()
    return r, {key} | {x['id'] for x in rows}, {_digits(x['phone']) for x in rows} - {''}


def _blocked(conn, co, m, keys, phones):
    from modules.matching import _client_rejected, _not_a_fit, _people_in_mandate
    k, p = _people_in_mandate(conn, m['id'], co)
    if keys & k or phones & p:
        return 'This person is already on this job.'
    if keys & set(_not_a_fit(conn, co, m['id'])):
        return 'The recruiter marked this person "Not a fit" for this job.'
    k, p = _client_rejected(conn, co, m['client'])
    if keys & k or phones & p:
        return '%s rejected this person before.' % (m['client'] or 'This client')
    return ''


def _reason(v):
    from modules.naukri_screen import redact
    v = ' '.join(str(v or '').split())
    if len(v) < MIN_REASON:
        raise Bad('Write one line of reason: why should the recruiter call this person for this job?')
    if len(v) > MAX_REASON:
        raise Bad('Not saved: the reason has %d characters, the limit is %d.' % (len(v), MAX_REASON))
    if redact(v) != v:
        raise Bad('Not saved: leave phone numbers and e-mail addresses out of the reason.')
    return v


def _not_seen_by(conn, co, mid, r):
    """Recruiters of the job who cannot see this person, because the person is on a job that is not theirs."""
    from modules.access import pool_mandate_id
    if not r['mandate_id'] or r['mandate_id'] == pool_mandate_id(conn, co):
        return []
    return [x['name'] for x in conn.execute(
        "SELECT COALESCE(NULLIF(u.display_name,''), u.username) AS name FROM mandate_assignees a JOIN users u ON u.id=a.user_id WHERE a.company_id=? AND a.mandate_id=? "
        "AND a.is_active=1 AND COALESCE(u.is_company_admin,0)=0 AND COALESCE(u.role,'')<>'admin' AND NOT EXISTS (SELECT 1 FROM mandate_assignees b "
        'WHERE b.user_id=a.user_id AND b.company_id=a.company_id AND b.mandate_id=? AND b.is_active=1) ORDER BY 1', (co, mid, r['mandate_id']))]


def _open(conn, co, mid):
    """Open suggestions of people who are not on the job by another way."""
    from modules.matching import _people_in_mandate
    there, _p = _people_in_mandate(conn, mid, co)
    return [r for r in conn.execute("SELECT * FROM ra_suggestions WHERE company_id=? AND mandate_id=? AND status='open' ORDER BY id DESC", (co, mid)).fetchall()
            if r['person_key'] not in there and r['candidate_id'] not in there]


def _public(conn, co, mid, r, waiting):
    c = conn.execute('SELECT id, name, designation, company, mandate_id FROM candidates WHERE id=? AND owner_id=?', (r['candidate_id'], co)).fetchone()
    return {'id': r['id'], 'candidate_id': r['candidate_id'], 'name': c['name'] if c else '(deleted)', 'title': c['designation'] if c else '', 'company': c['company'] if c else '',
            'reason': r['reason'], 'status': 'open' if waiting else ('added' if r['status'] == 'open' else r['status']), 'at': r['created_at'], 'via': r['created_via'],
            'by': _name(conn, r['created_by']), 'decided_by': _name(conn, r['decided_by']) if r['decided_by'] else '', 'decided_at': r['decided_at'], 'decided_reason': r['decided_reason'],
            'not_seen_by': _not_seen_by(conn, co, mid, c) if c and waiting else []}


def counts(conn, co, mid):
    """For the report card."""
    n = {r[0]: r[1] for r in conn.execute('SELECT status, COUNT(*) FROM ra_suggestions WHERE company_id=? AND mandate_id=? GROUP BY status', (co, mid))}
    waiting = len(_open(conn, co, mid))
    return {'suggested': sum(n.values()), 'open': waiting, 'added': n.get('added', 0) + n.get('open', 0) - waiting, 'not_fit': n.get('not_fit', 0), 'removed': n.get('removed', 0)}


# ══════════════════════════════════════════════════════════════════════════
#  Routes
# ══════════════════════════════════════════════════════════════════════════
@bp.route('/mandate/<int:mid>/suggestions', methods=['GET'])
@_admin
def read(conn, co, mid):
    """People the Research Agent suggested for one mandate, with the reason and what the recruiter decided."""
    job(conn, co, mid)
    wait = {r['id'] for r in _open(conn, co, mid)}
    rows = conn.execute("SELECT * FROM ra_suggestions WHERE company_id=? AND mandate_id=? ORDER BY status<>'open', id DESC LIMIT 60", (co, mid)).fetchall()
    return {'suggestions': [_public(conn, co, mid, r, r['id'] in wait) for r in rows], 'open': len(wait), 'limit': MAX_OPEN}


@bp.route('/mandate/<int:mid>/suggestions', methods=['POST'])
@_admin
def add(conn, co, mid):
    d = _body()
    why = _reason(d.get('reason'))
    _lock(conn)
    m = conn.execute('SELECT id, role, client, status FROM mandates WHERE id=? AND owner_id=?', (mid, co)).fetchone()
    if not m:
        raise Bad('Mandate not found.', 404)
    if (m['status'] or 'active').lower() != 'active':
        raise Bad('This job is not active.', 409)
    r, keys, phones = _person(conn, co, _int(d.get('candidate_id')))
    bad = _blocked(conn, co, m, keys, phones)
    if not bad:
        from modules import ma_limits
        bad = ma_limits.on_profile(ma_limits.active(conn, co, m['client']), conn.execute('SELECT company FROM candidates WHERE id=?', (r['id'],)).fetchone()['company']).get('client_limit')
    if bad:
        raise Bad('Not suggested. ' + bad, 409)
    waiting = _open(conn, co, mid)
    if any(x['person_key'] in keys or x['candidate_id'] in keys for x in waiting):
        raise Bad('This person is suggested for this job already.', 409)
    if len(waiting) >= MAX_OPEN:
        raise Bad('%d suggestions wait for the recruiter already, and that is the limit. Remove one first.' % MAX_OPEN, 409)
    sid = conn.execute('INSERT INTO ra_suggestions (company_id, mandate_id, candidate_id, person_key, reason, created_by, created_via, created_at) VALUES (?,?,?,?,?,?,?,?)',
                       (co, mid, r['id'], int(r['copied_from'] or 0) or r['id'], why, int(real_user_id() or 0), _via(d), ts())).lastrowid
    out = _public(conn, co, mid, conn.execute('SELECT * FROM ra_suggestions WHERE id=?', (sid,)).fetchone(), True)
    conn.commit()
    return {'suggestion': out, 'open': len(waiting) + 1, 'limit': MAX_OPEN,
            'note': 'Shown on Matching Candidates. The recruiter decides: nobody was added to the job.'}


@bp.route('/mandate/<int:mid>/suggestions/remove', methods=['POST'])
@_admin
def remove(conn, co, mid):
    d = _body()
    _lock(conn)
    job(conn, co, mid)
    cid = _int(d.get('candidate_id'))
    r = conn.execute('SELECT copied_from FROM candidates WHERE id=? AND owner_id=?', (cid, co)).fetchone()
    key = int(r['copied_from'] or 0) if r else 0
    n = conn.execute("UPDATE ra_suggestions SET status='removed', decided_by=?, decided_at=? WHERE company_id=? AND mandate_id=? AND status='open' AND (candidate_id=? OR person_key IN (?,?))",
                     (int(real_user_id() or 0), ts(), co, mid, cid, cid, key or cid)).rowcount
    if not n:
        raise Bad('There is no open suggestion of this person for this job.', 404)
    conn.commit()
    return {'removed': cid, 'open': len(_open(conn, co, mid)), 'limit': MAX_OPEN}
