"""
Research Agent, Wave 3B: client effort report (modules/ra_report.py). Made-up data only.
Run:   pytest test_ra_report.py -q
"""
import json

import pytest

import test_ra_search as R
from test_ra_search import ADMIN, CO, FREE, J1, J2, JO, OADMIN, RIYA, card, cl, ok, ready, srv  # noqa: F401 (srv is a fixture)

U = '/api/ra/mandate/%d/client-report' % J1


@pytest.fixture(autouse=True)
def fresh(srv):
    R.fresh.__wrapped__(srv) if hasattr(R.fresh, '__wrapped__') else R.fresh.__pytest_wrapped__.obj(srv)
    c = srv.get_db()
    c.execute('DELETE FROM stage_history WHERE candidate_id IN (SELECT id FROM candidates WHERE owner_id=?)', (CO,))
    c.execute('DELETE FROM candidates WHERE owner_id=?', (CO,))
    c.execute('DELETE FROM mandate_job_profile WHERE company_id=?', (CO,))
    c.execute("UPDATE mandates SET role='LV Sales Manager', client='Demo Client', location='Pune', ctc_max=77 WHERE id=?", (J1,))
    c.commit(); c.close()


def screen(srv, rows, day='2026-11-10', sid=0, mid=J1):
    """rows: (card text, verdict, reason, parts)"""
    gid, rid = R.paste(srv, [r[0] for r in rows], mid=mid, string_id=sid)
    c = srv.get_db()
    cards = json.loads(c.execute('SELECT cards FROM ext_screen_runs WHERE id=?', (rid,)).fetchone()[0])
    for n, (x, r) in enumerate(zip(cards, rows)):
        x.update(verdict=r[1], reason=r[2], parts=r[3])
        c.execute('UPDATE ra_sightings SET verdict=?, seen_at=? WHERE run_id=? AND card_no=?', (r[1], day + 'T10:00:00', rid, n))
    c.execute('UPDATE ext_screen_runs SET cards=?, created_at=? WHERE id=?', (json.dumps(cards), day + 'T10:00:00', rid))
    c.commit(); c.close()
    return gid


def person(srv, name, stage, moves=(), mid=J1):
    c = srv.get_db()
    cid = c.execute("INSERT INTO candidates (name, mandate_id, owner_id, stage, created_at) VALUES (?,?,?,?,'2026-11-01')", (name, mid, CO, stage)).lastrowid
    for to, note, day in moves:
        c.execute("INSERT INTO stage_history (candidate_id, from_stage, to_stage, note, created_at) VALUES (?,'',?,?,?)", (cid, to, note, day))
    c.commit(); c.close()


def get(srv, **q):
    r = ok(cl(srv).get(U, query_string=q))
    return r['report'], r['for_admin']


LOW = {'role': 1, 'domain': 3, 'core': 2, 'exp': 8, 'location': 5, 'ctc': 5}
GOOD = {'role': 4, 'domain': 4, 'core': 3, 'exp': 8, 'location': 5, 'ctc': 5}


def test_client_page_contains_none_of_the_hidden_items(srv):
    a = cl(srv)
    s = ready(srv, '"SECRETSTRING" AND sales', filters='SECRETFILTER', reason='SECRETREASON', angle='SECRETANGLE')
    screen(srv, [(card('Asha Verma', 'Hidden Avoid Works'), 'skip', 'Current company is on the avoid list (Hidden Avoid Works)', LOW),
                 (card('Vikram Rao', 'Demo Switchgear'), 'skip', 'Breaks your rule: SECRETRULE', LOW),
                 (card('Meena Pillai', 'Demo Switchgear'), 'skip', 'CTC above budget (88 LPA vs 77 LPA). SECRETWORDS', LOW),
                 (card('Suresh Nair', 'Demo Client Ltd'), 'open', 'SECRETWORDS', GOOD),
                 (card('Kiran Shah', 'Client Group Co'), 'maybe', 'SECRETWORDS', GOOD)], sid=s['id'])
    person(srv, 'Tara Sharma', 'Interested', [('Interested', 'SECRETNOTE', '2026-11-12')])
    person(srv, 'Omkar Joshi', 'Shared with Client', [('Shared with Client', 'SECRETNOTE', '2026-11-13')])
    ok(a.post('/api/ra/rules', json={'level': 'position', 'mandate_id': J1, 'text': 'SECRETRULE'}))
    ok(a.post('/api/ra/mandate/%d/note' % J1, json={'note': {'understanding': 'SECRETRESEARCH'}}))
    ok(a.post('/api/ra/mandate/%d/next' % J1, json={'text': 'SECRETACTION'}))
    c = srv.get_db()
    c.execute("INSERT INTO mandate_job_profile (company_id, mandate_id, profile, status) VALUES (?,?,?,'ai')", (CO, J1, json.dumps(
        {'companies': {'target': ['Demo Switchgear', 'Client Group Co'], 'ok': [], 'avoid': ['Hidden Avoid Works', 'Client Group Co']}})))
    c.commit(); c.close()
    report, admin = get(srv, to='2099-12-31')
    page = a.get(U + '/page?to=2099-12-31')
    assert page.status_code == 200 and page.mimetype == 'text/html'
    seen = (json.dumps(report) + page.get_data(as_text=True)).lower()
    for x in ('secret', s['number'], 'asha', 'verma', 'vikram', 'meena', 'suresh', 'kiran', 'tara', 'omkar', 'joshi', '88', 'lpa', '77 ', 'avoid', 'hidden', 'client group',
              'demo client ltd', 'rule', 'budget', 'naukri', 'warning'):
        assert x.lower() not in seen, x
    assert set(report) == {'agency', 'client', 'role', 'location', 'period_from', 'period_to', 'prepared_on', 'searches', 'people_reviewed', 'shortlisted', 'submitted',
                           'companies_covered', 'cities_covered', 'company_names', 'city_names', 'reasons'}
    assert (report['people_reviewed'], report['shortlisted'], report['submitted'], report['searches']) == (5, 2, 1, 1)
    assert report['company_names'] == ['Demo Switchgear'] and report['city_names'] == ['Pune']
    assert {(x['reason'], x['people']) for x in report['reasons']} == {
        ('Current employer not suitable', 1), ('Another requirement of the role not met', 1), ('Salary above the range', 1)}


def test_people_count_once_and_only_in_the_period(srv):
    x = card('Asha Verma', 'Demo Switchgear')
    screen(srv, [(x, 'skip', '', LOW), (card('Vikram Rao', 'Panel Works', city='Mumbai'), 'open', '', GOOD)], '2026-10-05')
    screen(srv, [(x, 'open', '', GOOD), (card('Asha Verma', 'Other Maker', exp='15y 0m'), 'skip', '', LOW)], '2026-11-05')
    screen(srv, [(card('Not Here', 'Demo Switchgear'), 'open', '', GOOD)], '2026-11-05', mid=J2)
    r, adm = get(srv)
    assert r['people_reviewed'] == 2                         # 4 cards; two are one person, one is possibly the same
    assert r['period_from'] == '2026-10-05' and any('counted once: 2 people, not 3' in w for w in adm['warnings'])
    assert [x['reason'] for x in r['reasons']] == ['Different kind of work']                       # the latest card decides
    r, _x = get(srv, **{'from': '2026-10-01', 'to': '2026-10-31'})
    assert r['people_reviewed'] == 2 and r['period_to'] == '2026-10-31'
    assert get(srv, **{'from': '2026-09-01', 'to': '2026-09-30'})[0].get('people_reviewed') is None
    assert 'No screened people' in get(srv, **{'from': '2026-09-01', 'to': '2026-09-30'})[1]['warnings'][-1]
    for q in ({'from': 'x'}, {'from': '2026-12-01', 'to': '2026-11-01'}):
        assert cl(srv).get(U, query_string=q).status_code == 400 and cl(srv).get(U + '/page', query_string=q).status_code == 400


def test_unrecorded_searches_are_never_shown_as_a_number(srv):
    s = ready(srv)
    day = srv.ts()[:10]
    screen(srv, [(card('Asha Verma'), 'open', '', GOOD)], day, s['id'])
    assert get(srv)[0]['searches'] == 1 and 'search run<' in cl(srv).get(U + '/page').get_data(as_text=True)
    gid = screen(srv, [(card('Vikram Rao'), 'open', '', GOOD)], day)
    r, adm = get(srv)
    assert 'searches' not in r and 'search run<' not in cl(srv).get(U + '/page').get_data(as_text=True)
    assert 'Recorded searches: 1' in adm['warnings'][0]
    ok(cl(srv).post('/api/ra/analyses/%d/link' % gid, json={'string_id': s['id']}))
    assert get(srv)[0]['searches'] == 1


def test_pipeline_counts_from_the_day_on_this_job(srv):
    person(srv, 'A', 'Not Interested', [('Interested', '', '2026-11-03'), ('Not Interested', '', '2026-11-09')])
    person(srv, 'B', 'Client Rejected on Paper', [('Shared with Client', '', '2026-11-20')])
    person(srv, 'C', 'Interested')                                                                  # no date
    person(srv, 'D', 'Shared with Client', [('Shared with Client', '', '2026-11-02'), ('', 'Moved from "Old job" to "LV Sales Manager"', '2026-11-08')])
    person(srv, 'E', 'Interested', [('Interested', '', '2026-11-02'), ('', 'Moved from "LV Sales Manager" to "Other"', '2026-11-08')], mid=J2)
    r, adm = get(srv)
    assert (r['shortlisted'], r['submitted'], r['period_from']) == (3, 1, '2026-11-03')
    w = ' '.join(adm['warnings'])
    assert '1 people on the pipeline have no date' in w and '1 people were moved here' in w and '1 people were moved from a job' in w
    r, _x = get(srv, **{'from': '2026-11-01', 'to': '2026-11-10'})
    assert (r['shortlisted'], r['submitted']) == (2, 0)


def test_reason_groups():
    from modules.ra_report import reason_kind as k
    assert k({'reason': 'Wrong kind of role for this job. x', 'parts': GOOD}) == 'function'
    assert k({'parts': dict(GOOD, domain=0)}) == 'industry' and k({'parts': dict(GOOD, core=0)}) == 'skills'
    assert k({'parts': dict(GOOD, exp=0)}) == 'experience' and k({'parts': dict(GOOD, location=1)}) == 'location'
    assert k({'parts': GOOD}) == '' and k({}) == ''


def test_names_can_be_left_out_and_text_is_escaped(srv):
    screen(srv, [(card('Asha Verma', 'Demo Switchgear Pvt Ltd'), 'open', '', GOOD), (card('Vikram Rao', 'Panel Works'), 'open', '', GOOD),
                 (card('Meena Pillai', 'Freelancer'), 'open', '', GOOD)])
    r, adm = get(srv, hide='Demo Switchgear')
    assert r['company_names'] == ['Panel Works'] and r['companies_covered'] == 1
    assert {(c['name'], c['shown']) for c in adm['companies']} == {('Demo Switchgear Pvt Ltd', False), ('Panel Works', True)}
    c = srv.get_db(); c.execute("UPDATE mandates SET role='<script>x</script>' WHERE id=?", (J1,)); c.commit(); c.close()
    assert '<script>x' not in cl(srv).get(U + '/page').get_data(as_text=True)


def test_access_and_connector(srv):
    for u in (U, U + '/page'):
        assert cl(srv, RIYA).get(u).status_code == 403 and cl(srv, FREE).get(u).status_code == 403
        assert cl(srv, OADMIN).get(u).status_code in (403, 404)
        assert srv.app.test_client().get(u).status_code in (302, 401)
    import mcp_server as m
    t = [x for x in m.TOOLS if x['name'] == 'ra_client_report'][0]
    assert not t.get('write') and not [x for x in m.TOOLS if 'report' in x['name'] and x.get('write')]
