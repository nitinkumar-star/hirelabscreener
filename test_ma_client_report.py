"""Memory Agent, Wave 3A: report card of a client and the note before a call. Made-up people and clients only."""

import pytest

from test_ma_joining import clean  # noqa: F401
from test_ma_money import empty, invoice  # noqa: F401
from test_ma_points import MAIL, add, fresh, person, pt, yes  # noqa: F401
from test_ra_search import ADMIN, CO, FREE, J1, J2, JO, OADMIN, OTHER, RIYA, cl, ok, srv  # noqa: F401
from test_sa_check import q

R, N, C = '/api/ma/client-report', '/api/ma/call-note', 'Demo Client'


@pytest.fixture(autouse=True)
def tidy(srv, empty):
    for t in ('candidate_reasons', 'crm_activities', 'crm_clients', 'memory_notes', 'mandate_client_notes', 'interviews', 'ma_client_limits', 'ma_runs'):
        q(srv, 'DELETE FROM ' + t)
    q(srv, 'DELETE FROM stage_history WHERE candidate_id NOT IN (SELECT id FROM candidates)')
    srv._day = '2027-01-31'


def path(srv, name, *steps, mid=J1, co=CO):
    """A person who went through [(day, stage)]."""
    srv_day, srv._day = srv._day, steps[0][0]
    cid, old = person(srv, name, steps[-1][1], mid, co), 'Sourced'
    srv._day = srv_day
    for d, s in steps:
        q(srv, 'INSERT INTO stage_history (candidate_id, from_stage, to_stage, created_at) VALUES (?,?,?,?)', cid, old, s, d + 'T10:00:00')
        old = s
    return cid


def get(srv, uid=ADMIN, **kw):
    return ok(cl(srv, uid).get(R, query_string=dict({'client': C, 'month': '2027-01'}, **kw)))


def note(srv, client=C):
    return ok(cl(srv).get(N, query_string={'client': client}))


S, I, X = 'Shared with Client', 'Interview Inprocess', 'Client Rejected on Paper'


def fill(srv):
    for i in range(5):
        path(srv, 'Person %d' % i, ('2027-01-0%d' % (i + 1), S), ('2027-01-1%d' % i, X if i < 2 else I))         # 9 days each
    path(srv, 'Asha Verma', ('2027-01-05', S), ('2027-01-08', I), ('2027-01-15', 'Placed'), ('2027-01-28', 'Joined'), mid=J2)
    path(srv, 'Bela Shah', ('2026-12-20', S), ('2027-01-02', 'Placed'), ('2027-01-20', 'Not Interested'))
    path(srv, 'Chitra Joshi', ('2027-01-25', S))
    path(srv, 'Dev Pillai', ('2027-01-26', 'Interested'))


def test_numbers_of_a_month(srv):
    fill(srv)
    d = get(srv)
    assert d['people'] == {'shortlisted': 8, 'shared': 7, 'selected': 2, 'offers_accepted': 2, 'joined': 1, 'rejected': 2, 'dropped_after_offer': 1, 'left_after_joining': 0}
    assert d['feedback_days'] == {'cases': 7, 'average': round((9 * 5 + 3 + 13) / 7, 1)}
    assert d['waiting_now'] == {'cvs': 1, 'oldest_days': 6} and (d['from'], d['to']) == ('2027-01-01', '2027-01-31')
    dec = get(srv, month='2026-12')
    assert dec['people']['shared'] == 1 and dec['feedback_days'] == {'cases': 0, 'average': 'not enough data'} and dec['so_far'] is False


def test_same_numbers_as_the_client_reports_of_the_jobs(srv):
    fill(srv)
    q(srv, "DELETE FROM stage_history WHERE candidate_id=(SELECT id FROM candidates WHERE name='Chitra Joshi')")     # no date: in every period, there and here
    d = get(srv)
    jobs = [ok(cl(srv).get('/api/ra/mandate/%d/client-report?from=2027-01-01&to=2027-01-31' % j))['report'] for j in (J1, J2)]
    assert d['people']['shared'] == sum(j['submitted'] for j in jobs) and d['people']['shortlisted'] == sum(j['shortlisted'] for j in jobs)
    assert any('no date for the stage' in n for n in d['notes'])


def test_few_cases_and_late_updates(srv):
    for i in range(4):
        path(srv, 'P %d' % i, ('2027-01-02', S), ('2027-01-05', I))
    path(srv, 'Same Day', ('2027-01-10', S), ('2027-01-10', X))
    path(srv, 'Said No', ('2027-01-10', S), ('2027-01-12', 'Not Interested'))         # the candidate, not the client
    d = get(srv)
    assert d['feedback_days'] == {'cases': 4, 'average': 'not enough data'} and any('1 person was moved to Shared and to the next stage on the same day' in n for n in d['notes'])
    assert d['few_rejections'] and any('Missing reasons' in n for n in d['notes'])


def test_the_date_of_the_mail_counts_for_feedback(srv):
    srv._day = '2027-01-20'
    cid = person(srv)
    n = add(srv, pt(candidate_id=cid, proof=dict(MAIL, date='2027-01-10')))['results'][0]['number']
    yes(srv, n)
    q(srv, "INSERT INTO stage_history (candidate_id, from_stage, to_stage, created_at) VALUES (?,?,?,'2027-01-20T12:00:00')", cid, S, I)
    q(srv, 'UPDATE candidates SET stage=? WHERE id=?', I, cid)
    d = get(srv)
    assert d['feedback_days']['cases'] == 1 and any('client e-mail' in x for x in d['notes'])


def test_reasons(srv):
    cid = path(srv, 'Asha Verma', ('2027-01-05', S), ('2027-01-09', X))
    path(srv, 'Bela Shah', ('2027-01-05', S), ('2027-01-09', X))
    from modules.insight_capture import CODES
    code = CODES['client_reject'][0]
    q(srv, 'INSERT INTO candidate_reasons (owner_id, candidate_id, stage, reason_code, created_at) VALUES (?,?,?,?,?)', CO, cid, X, code, '2027-01-09')
    d = get(srv)
    assert [r['people'] for r in d['reject_reasons']] == [1] and d['people']['rejected'] == 2 and any('1 rejection is without a written reason' in n for n in d['notes'])


def test_money(srv):
    for i in range(5):
        x = invoice(srv, date='2026-11-01')
        q(srv, "UPDATE invoices SET status='paid', received_date='2027-01-1%d', received_amount=108000 WHERE id=?" % i, x)
    invoice(srv, date='2027-01-05', buyer='Demo Client Pvt Ltd')
    q(srv, 'UPDATE invoices SET mandate_id=? WHERE id=?', J1, invoice(srv, date='2027-01-06', buyer='Quite Another Name'))
    invoice(srv, date='2027-01-06', buyer='Northwind Electric')
    d = get(srv)
    assert d['money'] == {'billed': 200000, 'invoices': 2, 'received': 540000, 'payment_days': {'cases': 5, 'average': 72.0}}
    assert any('Quite Another Name' in n for n in d['notes'])
    assert not q(srv, 'SELECT 1 FROM finance_settings')


def test_periods_and_unknown_clients(srv):
    c = cl(srv)
    assert C in ok(c.get(R))['clients']
    for bad in ({'month': '2027-13'}, {'month': '2027-02'}, {'from': '2027-01-10', 'to': '2027-01-01'}, {'from': 'x'}):
        assert c.get(R, query_string=dict({'client': C}, **bad)).status_code == 400
    assert c.get(R, query_string={'client': 'Nobody Ltd'}).status_code == 404 and c.get(N).status_code == 404
    assert ok(c.get(R, query_string={'client': C}))['from'] == '2027-01-01'


def test_other_names_of_a_client_are_one_client(srv):
    path(srv, 'Asha Verma', ('2027-01-05', S))
    old = q(srv, 'SELECT client FROM mandates WHERE id=?', J2)[0][0]
    try:
        q(srv, "UPDATE mandates SET client='Demo Holdings' WHERE id=?", J2)
        path(srv, 'Bela Shah', ('2027-01-05', S), mid=J2)
        assert get(srv)['people']['shared'] == 1
        ok(cl(srv).post('/api/ma/limits', json={'client': C, 'kind': 'name', 'value': 'Demo Holdings'}))
        d = get(srv)
        assert d['people']['shared'] == 2 and d['names'] == ['Demo Client', 'Demo Holdings'] and get(srv, client='Demo Holdings')['people']['shared'] == 2
        names = ok(cl(srv).get(R))['clients']
        assert len([n for n in names if n in d['names']]) == 1
    finally:
        q(srv, 'UPDATE mandates SET client=? WHERE id=?', old, J2)


def test_call_note(srv):
    path(srv, 'Asha Verma', ('2027-01-20', S))
    b = path(srv, 'Bela Shah', ('2027-01-20', S), ('2027-01-22', I))
    path(srv, 'Chitra Joshi', ('2027-01-22', 'Placed'))
    q(srv, "INSERT INTO interviews (candidate_id, mandate_id, owner_id, round_name, scheduled_at, status) VALUES (?,?,?,'Round 1','2027-01-25T11:00:00','scheduled')", b, J1, CO)
    task = "INSERT INTO reminders (candidate_id, mandate_id, owner_id, note, due_at, done, auto_rule) VALUES (0,?,?,?,?,0,?)"
    q(srv, task, J1, CO, 'Send two more CVs, call 9000000000', '2027-01-30', '')
    q(srv, task, J1, CO, 'Make the invoice: X', '2027-01-30', 'ma_inv:1')
    q(srv, "INSERT INTO crm_clients (id, company_id, name) VALUES (9461,?,'Demo Client Pvt Ltd')", CO)
    q(srv, "INSERT INTO crm_activities (company_id, client_id, activity_type, subject, due_at, status) VALUES (?,9461,'followup','Send the new terms','2027-02-05','open')", CO)
    m = "INSERT INTO memory_notes (company_id, scope, entity_name, title, content, tags, status, updated_at) VALUES (?,'client',?,?,?,?,'active','2027-01-15')"
    q(srv, m, CO, C, 'Promise', 'We send 3 CVs every Friday', '[]')
    q(srv, m, CO, C, 'Lessons', 'Only for the agent', '["sa"]')
    q(srv, m, OTHER, C, 'Secret', 'Of another company', '[]')
    ok(cl(srv).post('/api/ma/limits', json={'client': C, 'kind': 'company', 'value': 'Northwind Electric', 'scope': 'current'}))
    d = note(srv)
    assert [w['name'] for w in d['waiting']] == ['Asha Verma'] and [i['name'] for i in d['interviews_without_result']] == ['Bela Shah']
    assert [(t['from'], t['late']) for t in d['open_tasks']] == [('task', True), ('CRM', False)] and '9000000000' not in str(d)
    assert [x['what'] for x in d['written_notes']] == ['Promise: We send 3 CVs every Friday'] and d['limits'] == ['Northwind Electric: current employees only']
    assert {j['mandate_id'] for j in d['jobs']} == {J1, J2}
    qs = d['questions']
    assert len(qs) <= 5 and 'interview of Bela Shah on 25 Jan 2027' in qs[0] and 'feedback on Asha Verma, shared 11 days ago?' in qs[1] and 'joining date of Chitra Joshi' in qs[2]


def test_who_may_see(srv):
    fill(srv)
    for uid in (RIYA, FREE):
        assert {cl(srv, uid).get(R).status_code, cl(srv, uid).get(N + '?client=' + C).status_code} == {403}
    o = cl(srv, OADMIN)
    r = o.get(R, query_string={'client': C, 'month': '2027-01'})
    assert r.status_code == 404 or sum(r.get_json()['people'].values()) == 0


def test_the_first_daily_read_of_a_month_names_the_reports(srv):
    fill(srv)
    srv._day = '2027-02-02'
    t = lambda: ok(cl(srv).get('/api/ma/today'))
    d = t()
    assert d['client_reports_ready'] == {'month': '2027-01', 'clients': [C], 'more': 0}
    add(srv, run_as_of=d['as_of'])
    assert 'client_reports_ready' not in t()


def test_the_candidate_pool_is_not_a_client(srv):
    add_job = "INSERT INTO mandates (id, owner_id, client, role, status, created_at) VALUES (?,?,?,?,?,'2027-01-01')"
    q(srv, add_job, 946191, CO, 'Central Database', 'Any', 'closed')                        # an old job with this client name
    q(srv, add_job, 946192, CO, 'Own Agency', 'Central Database', 'central')                # the pool itself
    try:
        path(srv, 'Asha Verma', ('2027-01-05', S), mid=946191)
        names = ok(cl(srv).get(R))['clients']
        terms = [r['client'] for r in ok(cl(srv).get('/api/ma/money?view=terms'))['rows']]
        for l in (names, ok(cl(srv).get('/api/ma/limits'))['clients'], terms):
            assert C in l and 'Central Database' not in l and 'Own Agency' not in l
        srv._day = '2027-02-02'
        assert 'client_reports_ready' not in ok(cl(srv).get('/api/ma/today'))
    finally:
        q(srv, 'DELETE FROM mandates WHERE id IN (946191,946192)')


def test_call_note_on_real_life_data(srv):
    from modules.insight_capture import CODES
    a, b = CODES['client_reject'][:2]
    say = lambda cid, code: q(srv, 'INSERT INTO candidate_reasons (owner_id, candidate_id, stage, reason_code, created_at) VALUES (?,?,?,?,?)', CO, cid, X, code, '2027-01-09')
    ids = [path(srv, 'Person %d' % i, ('2027-01-05', S), ('2027-01-09', X)) for i in range(12)]
    for i in ids[:4]:
        say(i, a)
    old = q(srv, 'SELECT location FROM mandates WHERE id=?', J1)[0][0]
    try:
        q(srv, "UPDATE mandates SET location='Pune' WHERE id=?", J1)
        for t in ('Feedback chaser sent to someone: Re: 3 profiles', 'Client wants people from Pune'):
            q(srv, "INSERT INTO mandate_client_notes (mandate_id, owner_id, note, created_at, is_active) VALUES (?,?,?,'2027-01-10',1)", J1, CO, t)
        d = note(srv)
        assert {j['mandate_id']: j['location'] for j in d['jobs']}[J1] == 'Pune'
        assert [x['what'] for x in d['written_notes']] == ['Client wants people from Pune']
        assert not any('rejections' in x for x in d['questions'])                           # 4 written reasons of 12 rejections: no pattern
        say(ids[4], b)
        assert any('4 of the 5 rejections with a written reason' in x for x in note(srv)['questions'])
    finally:
        q(srv, 'UPDATE mandates SET location=? WHERE id=?', old, J1)
