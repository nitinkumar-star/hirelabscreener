"""
Did a lesson help, and the SA report card of a position (Screening Agent, Wave 3B).
Company admins only.

Did it help: search strings from before the approval against those after it, on
the jobs the lesson applies to. A percentage is shown only when at least 2 new
strings were screened and both sides have MIN_PEOPLE people. It shows what
happened, not why: another string, market or rule can also be the cause.

  after  = for a lesson RA reads: strings written after the approval
           for the screening or SA: strings first screened after the approval
  before = the other screened strings

Routes
  GET  /api/sa/lessons/<id>/effect        the numbers before and after
  POST /api/sa/lessons/<id>/advice        {"status": "Working" | "Removed", "reason"}   SA's suggestion; the admin decides on the screen
  GET  /api/sa/mandate/<id>/report-card   the report card of one position
"""

from flask import Blueprint

from modules import ra_people, register_migration, sa_links
from modules.ra_notes import company_key, job
from modules.ra_report import SHORTLISTED, reached
from modules.ra_search import RUN, Bad, _admin, _body, _lock, _via
from modules.sa_check import _line, by_string
from modules.sa_lessons import ABOUT, IN_USE, SELECT, _fits, _get, _log, label
from modules.shared import ts

bp = Blueprint('sa_report', __name__, url_prefix='/api/sa')

MIN_PEOPLE, MIN_STRINGS, MIN_CHECKED = 20, 2, 20
NOT_ENOUGH = 'not enough data'


@register_migration
def migrate(conn):
    cols = {r[1] for r in conn.execute('PRAGMA table_info(sa_lessons)')}
    for c in ('advice', 'advice_why', 'advice_at'):
        if cols and c not in cols:
            conn.execute("ALTER TABLE sa_lessons ADD COLUMN %s TEXT DEFAULT ''" % c)
    conn.commit()


def pct(part, whole, least):
    return round(100.0 * part / whole, 1) if whole >= least else NOT_ENOUGH


# ══════════════════════════════════════════════════════════════════════════
#  Before and after
# ══════════════════════════════════════════════════════════════════════════
def _scope(conn, co, l):
    """Ids of the jobs a lesson applies to, closed ones too."""
    if l['level'] == 'position':
        return [l['mandate_id']]
    if l['level'] == 'family':
        return [r[0] for r in conn.execute('SELECT mandate_id FROM ra_job_family WHERE company_id=? AND family_id=?', (co, l['family_id']))]
    return [r['id'] for r in conn.execute('SELECT id, client FROM mandates WHERE owner_id=?', (co,)).fetchall() if company_key(r['client'] or '') == l['client_key']]


def _side(conn, co, strings, results, checks):
    n = ra_people.count(conn, co, 'string_id', [s['id'] for s in strings])
    got = [results[s['number']] for s in strings if s['number'] in results]
    out = {'strings': [s['number'] for s in strings][-10:], 'strings_count': len(strings), 'people': n['people'], 'open': n['open'], 'new': n['new'],
           'open_percent': pct(n['open'], n['people'], MIN_PEOPLE), 'checked_by_sa': len(checks), 'wrong_skips': sum(1 for c in checks if c['opinion'] == 'wrong_skip' and c['decision'] != 'no')}
    out['wrong_skips_per_100_checked'] = pct(out['wrong_skips'], len(checks), MIN_CHECKED)
    for k in ('cvs_added', 'shortlisted', 'rejected'):
        out[k] = sum(r[k] for r in got)
    return out


def effect(conn, co, l):
    """The numbers before and after the approval of one lesson."""
    mids = _scope(conn, co, l)
    q = ','.join('?' * len(mids)) or 'NULL'
    rows = conn.execute("SELECT s.id, s.number, s.mandate_id, s.created_at, (SELECT MIN(r.created_at) FROM ext_screen_runs r WHERE r.company_id=s.company_id AND r.string_id=s.id) AS first "
                        'FROM ra_strings s WHERE s.company_id=? AND s.status IN (?,?) AND s.mandate_id IN (%s) ORDER BY s.id' % q, [co] + list(RUN) + mids).fetchall()
    rows = [r for r in rows if r['first']]
    new = [r for r in rows if (r['created_at'] if ABOUT[l['about']] == 'RA' else r['first']) >= l['approved_at']]
    ids, res = {r['id'] for r in new}, {}
    for mid in {r['mandate_id'] for r in rows}:
        for x in by_string(conn, co, mid, sa_links.linked(conn, co, mid)):
            o = res.setdefault(x['string'], {'cvs_added': 0, 'shortlisted': 0, 'rejected': 0})
            for k in o:
                o[k] += x[k]
    checks = conn.execute('SELECT opinion, decision, created_at FROM sa_checks WHERE company_id=? AND mandate_id IN (%s)' % q, [co] + mids).fetchall()
    b = _side(conn, co, [r for r in rows if r['id'] not in ids], res, [c for c in checks if c['created_at'] < l['approved_at']])
    a = _side(conn, co, new, res, [c for c in checks if c['created_at'] >= l['approved_at']])
    miss = []
    if len(new) < MIN_STRINGS:
        miss.append('%d of %d new strings screened since the approval' % (len(new), MIN_STRINGS))
    for x, t in ((b, 'before'), (a, 'after')):
        if x['people'] < MIN_PEOPLE:
            miss.append('%d people %s, at least %d are needed' % (x['people'], t, MIN_PEOPLE))
    return {'lesson': label(l['number']), 'approved_at': l['approved_at'], 'before': b, 'after': a, 'enough': not miss, 'verdict': 'compare the numbers' if not miss else NOT_ENOUGH, 'missing': miss,
            'note': 'It shows what happened, not why. Another string, market or rule can also be the cause. People can still move on, so new strings have fewer results.'}


def _in_use(conn, co, lid):
    l = _get(conn, co, lid)
    if l['status'] not in IN_USE:
        raise Bad('This lesson is %s. Only a lesson in use can be measured.' % l['status'], 409)
    return l


@bp.route('/lessons/<int:lid>/effect', methods=['GET'])
@_admin
def lesson_effect(conn, co, lid):
    """Did a lesson help: people, Open, CVs and shortlisted before and after its approval."""
    l = _in_use(conn, co, lid)
    sa_links.work(conn, co)
    return effect(conn, co, l)


@bp.route('/lessons/<int:lid>/advice', methods=['POST'])
@_admin
def advice(conn, co, lid):
    d = _body()
    st, why = str(d.get('status') or '').strip().capitalize(), _line(d.get('reason'))
    if st not in ('Working', 'Removed'):
        raise Bad("status must be 'Working' or 'Removed'.")
    l = _in_use(conn, co, lid)
    if l['status'] == st:
        raise Bad('This lesson is already %s.' % st, 409)
    e = effect(conn, co, l)
    if not e['enough']:
        raise Bad('Not enough data yet: ' + '; '.join(e['missing']) + '.', 409)
    _lock(conn)
    _in_use(conn, co, lid)
    conn.execute('UPDATE sa_lessons SET advice=?, advice_why=?, advice_at=? WHERE id=?', (st, why, ts(), lid))
    _log(conn, co, lid, 'suggested: ' + st, why, _via(d))
    conn.commit()
    return {'lesson': label(l['number']), 'status': l['status'], 'suggested_status': st, 'note': 'The status did not change. The admin decides on the ATS screen: RA Desk, or the RA tab of the job.'}


# ══════════════════════════════════════════════════════════════════════════
#  The report card
# ══════════════════════════════════════════════════════════════════════════
@bp.route('/mandate/<int:mid>/report-card', methods=['GET'])
@_admin
def report_card(conn, co, mid):
    """How the Screening Agent did on one mandate: wrong Skips per 100 checked cards, suggested CVs that were good, shortlisted, lessons Working or Removed."""
    job(conn, co, mid)
    sa_links.work(conn, co)
    c = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(opinion='wrong_skip' AND decision<>'no'),0) AS found, COALESCE(SUM(opinion='wrong_skip' AND decision='yes'),0) AS yes, "
                     "COALESCE(SUM(opinion='wrong_skip' AND decision=''),0) AS waits, COALESCE(SUM(opinion='wrong_skip' AND decision='no'),0) AS no FROM sa_checks WHERE company_id=? AND mandate_id=?", (co, mid)).fetchone()
    listed = {r[0] for r in conn.execute('SELECT DISTINCT person_id FROM sa_cv_list WHERE company_id=? AND mandate_id=?', (co, mid))}
    root = lambda cid: conn.execute('SELECT COALESCE(NULLIF(copied_from,0), id) FROM candidates WHERE id=?', (cid,)).fetchone()[0]
    short = {root(p['id']) for p, stages, _m in reached(conn, co, mid) if any(s in SHORTLISTED for s, _d in stages)}
    people = {}
    for l in sa_links.linked(conn, co, mid):                     # newest first: the latest comparison of a person counts
        if l['person_id'] in listed:
            x = people.setdefault(l['person_id'], {'result': '', 'short': False})
            x['result'] = x['result'] or (l['cv_result'] if l['cv_result'] in ('good', 'wrong') else '')
            x['short'] = x['short'] or l['root'] in short
    good, wrong = (sum(1 for x in people.values() if x['result'] == r) for r in ('good', 'wrong'))
    s, v = _fits(conn, co, mid)
    rows = conn.execute(SELECT + ' AND ' + s + " AND l.approved_at<>'' ORDER BY l.id DESC", [co] + v).fetchall()
    use = [l for l in rows if l['status'] in IN_USE]
    return {'mandate_id': mid,
            'checks': {'checked': c['n'], 'wrong_skips': c['found'], 'confirmed_by_admin': c['yes'], 'waiting_for_admin': c['waits'], 'refused_by_admin': c['no'],
                       'wrong_skips_per_100_checked': pct(c['found'], c['n'], MIN_CHECKED)},
            'cvs': {'suggested': len(listed), 'added_to_ats': len(people), 'good_choice': good, 'wrong_choice': wrong, 'not_compared': len(people) - good - wrong,
                    'good_choice_percent': pct(good, good + wrong, MIN_PEOPLE), 'shortlisted': sum(1 for x in people.values() if x['short'])},
            'lessons': {'working': sum(1 for l in rows if l['status'] == 'Working'), 'approved': sum(1 for l in rows if l['status'] == 'Approved'), 'removed': sum(1 for l in rows if l['status'] == 'Removed')},
            'effects': [dict(effect(conn, co, l), lesson_id=l['id'], status=l['status'], suggestion=l['suggestion'], suggested_status=l['advice']) for l in use[:5]], 'effects_left_out': max(0, len(use) - 5),
            'note': "A percentage needs at least %d cards or CVs, else it says '%s'. A wrong Skip counts unless the admin refused it. Lessons are those approved for this job, its client or its family." % (MIN_PEOPLE, NOT_ENOUGH)}
