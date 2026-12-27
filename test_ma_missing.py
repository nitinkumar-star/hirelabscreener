"""Memory Agent, Wave 3B: missing data and the report card of the agent. Made-up people only."""

import pytest

from test_ma_client_report import I, S, X, path, tidy  # noqa: F401
from test_ma_joining import clean  # noqa: F401
from test_ma_money import empty  # noqa: F401
from test_ma_points import add, fresh, person, pt, yes  # noqa: F401
from test_ra_search import ADMIN, CO, FREE, J1, J2, OADMIN, OTHER, RIYA, cl, ok, srv  # noqa: F401
from test_sa_check import q

M, R = '/api/ma/missing', '/api/ma/report-card'


@pytest.fixture(autouse=True)
def contacts(srv, tidy):
    q(srv, "DELETE FROM crm_contacts")
    q(srv, 'UPDATE mandates SET spoc_contact_id=0 WHERE owner_id=?', CO)
    yield
    q(srv, 'UPDATE mandates SET spoc_contact_id=0 WHERE owner_id=?', CO)


def get(srv, url=M, uid=ADMIN, **kw):
    return ok(cl(srv, uid).get(url, query_string=kw))


def test_people_at_offer_without_a_joining_date(srv):
    a = path(srv, 'Asha Verma', ('2027-01-10', 'Placed'))
    b = path(srv, 'Bela Shah', ('2027-01-12', 'Placed'))
    path(srv, 'Chitra Joshi', ('2027-01-12', 'Joined'))
    path(srv, 'Dev Pillai', ('2027-01-12', I))
    q(srv, "UPDATE candidates SET joining_date='2027-02-10' WHERE id=?", b)
    d = get(srv, view='joining')
    assert [(x['candidate_id'], x['since']) for x in d['rows']] == [(a, '2027-01-10')] and d['counts']['joining'] == 1


def test_jobs_without_a_contact(srv):
    q(srv, "INSERT INTO crm_contacts (id, company_id, client_id, name, is_active) VALUES (9471,?,1,'Demo Contact',1),(9472,?,1,'Old Contact',0),(9473,?,1,'Other Agency',1)", CO, CO, OTHER)
    ids = lambda: {x['mandate_id'] for x in get(srv, view='contacts')['rows']}
    assert ids() == {J1, J2}
    q(srv, 'UPDATE mandates SET spoc_contact_id=9471 WHERE id=?', J1)
    q(srv, 'UPDATE mandates SET spoc_contact_id=9472 WHERE id=?', J2)
    assert ids() == {J2} and 'removed' in get(srv, view='contacts')['rows'][0]['why']
    q(srv, 'UPDATE mandates SET spoc_contact_id=9473 WHERE id=?', J2)
    assert ids() == {J2}
    try:
        q(srv, "UPDATE mandates SET status='closed' WHERE id=?", J2)
        assert ids() == set()
    finally:
        q(srv, "UPDATE mandates SET status='active' WHERE id=?", J2)


def test_same_lists_as_the_other_screens(srv):
    b = path(srv, 'Bela Shah', ('2027-01-20', I))
    iv = "INSERT INTO interviews (candidate_id, mandate_id, owner_id, round_name, scheduled_at, status, result) VALUES (?,?,?,'Round 1',?,'scheduled',?)"
    q(srv, iv, b, J1, CO, '2027-01-25T11:00:00', '')
    q(srv, iv, b, J1, CO, '2027-01-24T11:00:00', 'pass')
    q(srv, iv, b, J1, CO, '2027-02-24T11:00:00', '')
    path(srv, 'Asha Verma', ('2027-01-09', X))
    d = get(srv)
    today = ok(cl(srv).get('/api/ma/today'))
    assert d['counts']['interviews'] == today['total']['interviews_without_result'] == 1 and d['first']['interviews'][0]['mandate_id'] == J1
    assert d['counts']['reasons'] == ok(cl(srv).get('/api/sa/missing-reasons'))['total'] == 1 and set(d['first']) == set(d['counts'])


def test_pages_and_wrong_view(srv):
    for i in range(27):
        path(srv, 'Person %d' % i, ('2027-01-10', 'Placed'))
    a, b = get(srv, view='joining'), get(srv, view='joining', offset=25)
    assert (len(a['rows']), a['next_offset'], len(b['rows']), b['next_offset'], a['total']) == (25, 25, 2, None, 27) and len(get(srv)['first']['joining']) == 5
    assert cl(srv).get(M + '?view=x').status_code == 400


def test_report_card_of_the_agent(srv):
    srv._day = '2027-01-20'
    n = [add(srv, pt(candidate_id=person(srv, 'Person %d' % i)))['results'][0]['number'] for i in range(5)]
    yes(srv, n[0], 'Person 0'), yes(srv, n[1], 'Person 1')
    first = q(srv, 'SELECT id FROM ma_points WHERE number=?', int(str(n[0]).split('-')[-1]))[0][0]
    ok(cl(srv).post('/api/ma/points/%d/undo' % first, json={}))
    q(srv, "UPDATE ma_points SET status='No' WHERE number=?", int(str(n[2]).split('-')[-1]))
    q(srv, "UPDATE ma_points SET status='Later', later_date='2027-01-25' WHERE number=?", int(str(n[3]).split('-')[-1]))
    before = q(srv, 'SELECT COUNT(*) FROM ma_point_log')[0][0]
    t = get(srv, R)['total']
    assert t == {'raised': 5, 'yes': 2, 'no': 1, 'undone': 1, 'later': 1, 'waiting': 1, 'out_of_date': 0, 'yes_percent': 'not enough data'}
    d = get(srv, R, month='2027-01')
    assert sum(x['raised'] for x in d['by_type']) == 5 and len(d['undone']) == 1 and q(srv, 'SELECT COUNT(*) FROM ma_point_log')[0][0] == before
    srv._day = '2027-01-26'
    assert get(srv, R)['total']['waiting'] == 2                                  # the later date has come
    assert get(srv, R, month='2026-12')['total']['raised'] == 0


def test_weekly_reasons_in_the_first_read_since_saturday(srv):
    path(srv, 'Asha Verma', ('2027-01-09', X))
    t = lambda: ok(cl(srv).get('/api/ma/today'))
    srv._day = '2027-01-30'                                                       # a Saturday
    d = t()
    assert d['missing_reasons_this_week']['people'] == 1
    add(srv, run_as_of=d['as_of'])
    assert 'missing_reasons_this_week' not in t()
    srv._day = '2027-02-05'
    assert 'missing_reasons_this_week' not in t()
    srv._day = '2027-02-08'                                                       # Monday: no read on Saturday
    assert t()['missing_reasons_this_week']['people'] == 1


def test_who_may_see(srv):
    path(srv, 'Asha Verma', ('2027-01-10', 'Placed'))
    for uid in (RIYA, FREE):
        assert {cl(srv, uid).get(u).status_code for u in (M, R)} == {403}
    assert get(srv, uid=OADMIN)['counts']['joining'] == 0 and get(srv, R, uid=OADMIN)['total']['raised'] == 0
