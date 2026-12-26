"""
Research Agent, Wave 4B: "RA suggested" people (modules/ra_suggest.py, modules/matching.py). Made-up data only.
Run:   pytest test_ra_suggest.py -q
"""
import pytest

import test_ra_pack as K
from test_ra_pack import ats
from test_ra_search import ADMIN, CO, FREE, J1, J2, JO, OADMIN, RIYA, cl, ok, srv  # noqa: F401 (srv is a fixture)

U = '/api/ra/mandate/%d/suggestions' % J1
M = '/api/match/mandate/%d/' % J1
WHY = 'Sold MCCB to panel builders in Pune for six years'
POOL = 946190


@pytest.fixture(autouse=True)
def fresh(srv):
    (K.fresh.__wrapped__ if hasattr(K.fresh, '__wrapped__') else K.fresh.__pytest_wrapped__.obj)(srv)
    c = srv.get_db()
    for t in ('ra_suggestions', 'match_feedback'):
        c.execute('DELETE FROM %s WHERE company_id=?' % t, (CO,))
    c.execute("INSERT OR REPLACE INTO mandates (id, role, client, status, owner_id, created_at) VALUES (?,'Any','Central Database','central',?,'2026-01-01')", (POOL, CO))
    c.execute("INSERT OR REPLACE INTO tenant_settings (company_id, key, value) VALUES (?,'central_mandate_id',?)", (CO, str(POOL)))
    c.execute("UPDATE mandates SET jd='Sell LV switchgear', location='Pune', ctc_max=10, exp_min=4, exp_max=10, status='active' WHERE id=?", (J1,))
    c.commit(); c.close()


def one(srv, name='Asha Verma', **kw):
    d = dict(company='Demo Switchgear', mid=POOL, stage='Central DB', experience=6, ctc_current=8, location='Pune')
    d.update(kw)
    return ats(srv, name, d.pop('company'), **d)


def suggest(srv, cid, why=WHY, uid=ADMIN, **kw):
    return cl(srv, uid).post(U, json=dict({'candidate_id': cid, 'reason': why}, **kw))


def rows(srv, uid=ADMIN, q=''):
    return ok(cl(srv, uid).get(M + 'candidates' + q))['results']


def answer(srv, cid, action, uid=RIYA, **kw):
    c = srv.get_db(); sid = c.execute('SELECT MAX(id) FROM ra_suggestions WHERE candidate_id=?', (cid,)).fetchone()[0]; c.close()
    return cl(srv, uid).post(M + 'suggestion/%d' % sid, json=dict({'action': action}, **kw))


def test_suggested_people_stand_first_with_the_same_score(srv):
    good, over, far = one(srv), one(srv, 'Vikram Rao', ctc_current=30), one(srv, 'Meena Pillai', location='Chennai')
    before = {x['id']: x['score'] for x in rows(srv, q='?show_out=1')}
    assert [x['id'] for x in rows(srv)] == [good, far]
    ok(suggest(srv, far)); r = ok(suggest(srv, over, 'Far over budget, but knows every panel builder in Pune', via='claude'))
    assert r['open'] == 2 and r['suggestion']['via'] == 'claude' and 'nobody was added' in r['note']
    now = rows(srv)
    assert [x['id'] for x in now] == [far, over, good]                     # out of range is shown too, with its reason
    assert now[0]['ra']['reason'] == WHY and now[2]['ra'] is None and now[1]['why_out']
    assert {x['id']: x['score'] for x in now} == {k: before[k] for k in (good, over, far)}
    assert [x['id'] for x in rows(srv, q='?min=99')] == [far, over]
    c = srv.get_db(); assert c.execute('SELECT COUNT(*) FROM candidates WHERE mandate_id=?', (J1,)).fetchone()[0] == 0; c.close()


def test_the_recruiter_adds_and_the_reason_stays(srv):
    cid = one(srv)
    ok(suggest(srv, cid))
    assert rows(srv, RIYA)[0]['ra']['reason'] == WHY                         # the recruiter of the job sees it
    r = ok(answer(srv, cid, 'add', score=88))
    assert r['added'] == 1
    c = srv.get_db()
    assert 'RA suggested: ' + WHY in c.execute('SELECT note FROM stage_history WHERE candidate_id=? ORDER BY id DESC', (cid,)).fetchone()[0]
    c.close()
    s = ok(cl(srv).get(U))
    assert s['open'] == 0 and (s['suggestions'][0]['status'], s['suggestions'][0]['decided_by'], s['suggestions'][0]['reason']) == ('added', 'ra_riya', WHY)
    assert suggest(srv, cid).status_code == 409
    n = ok(cl(srv).get('/api/ra/mandate/%d/report-card' % J1))['suggestions']
    assert n == {'suggested': 1, 'open': 0, 'added': 1, 'not_fit': 0, 'removed': 0}


def test_not_a_fit_and_undo(srv):
    cid = one(srv)
    ok(suggest(srv, cid))
    ok(answer(srv, cid, 'not_fit', reason='only Mumbai'))
    assert rows(srv) == []
    x = ok(cl(srv).get(U))['suggestions'][0]
    assert (x['status'], x['decided_reason'], x['reason']) == ('not_fit', 'only Mumbai', WHY)
    assert 'Not a fit' in suggest(srv, cid).get_json()['error']
    assert rows(srv, RIYA, '?show_hidden=1')[0]['ra']['id']
    ok(answer(srv, cid, 'undo'))
    assert rows(srv)[0]['ra']['reason'] == WHY and ok(cl(srv).get(U))['open'] == 1


def test_the_general_buttons_answer_a_mark_too(srv):
    a, b = one(srv), one(srv, 'Vikram Rao')
    ok(suggest(srv, a)); ok(suggest(srv, b))
    ok(cl(srv).post(M + 'add', json={'candidate_ids': [a]})); ok(cl(srv).post(M + 'feedback', json={'candidate_id': b}))
    assert sorted(x['status'] for x in ok(cl(srv).get(U))['suggestions']) == ['added', 'not_fit']
    assert answer(srv, a, 'add').status_code == 409                         # answered already


def test_recruiter_uses_matching_for_central_database_people(srv):
    a, b, other = one(srv), one(srv, 'Vikram Rao'), one(srv, 'Meena Pillai', mid=J2, stage='Called')
    r = cl(srv, RIYA)
    assert ok(r.post(M + 'add', json={'candidate_ids': [a], 'scores': {}}))['added'] == 1
    ok(r.post(M + 'feedback', json={'candidate_id': b, 'reason': 'only Mumbai'}))
    ok(r.post(M + 'feedback', json={'candidate_id': b, 'verdict': 'clear'}))
    # still closed: a person on somebody else's job, a job that is not theirs, the pool itself, other writes
    assert r.post(M + 'add', json={'candidate_ids': [other]}).status_code == 404
    assert r.post(M + 'add', json={'candidate_ids': [b, other]}).status_code == 404
    assert r.post(M + 'feedback', json={'candidate_id': other}).status_code == 404
    for mid in (J2, POOL, JO):
        for path, body in (('add', {'candidate_ids': [b]}), ('feedback', {'candidate_id': b})):
            assert r.post('/api/match/mandate/%d/%s' % (mid, path), json=body).status_code in (403, 404)
    assert r.put('/api/candidates/%d' % b, json={'name': 'X'}).status_code in (403, 404)
    for uid in (FREE, OADMIN):
        assert cl(srv, uid).post(M + 'add', json={'candidate_ids': [b]}).status_code in (403, 404)
    c = srv.get_db()
    assert [x[0] for x in c.execute('SELECT mandate_id FROM candidates WHERE id IN (?,?,?) ORDER BY id', (a, b, other))] == [J1, POOL, J2]
    c.close()


def test_who_cannot_be_suggested(srv):
    there = one(srv, 'Asha Verma', mid=J1, stage='Called')
    copy = one(srv, 'Asha Verma', copied_from=there)
    rejected = one(srv, 'Vikram Rao', mid=J2, stage='Client Rejected on Paper', phone='9800000001')
    twin = one(srv, 'V Rao', phone='+91 98000 00001')                       # the same phone on another record
    for cid, say in ((there, 'already on this job'), (copy, 'already on this job'), (rejected, 'rejected this person'), (twin, 'rejected this person')):
        r = suggest(srv, cid)
        assert r.status_code == 409 and say in r.get_json()['error'], say
    assert suggest(srv, 999999999).status_code == 404
    cid = one(srv, 'Meena Pillai')
    for why, say in (('', 'one line of reason'), ('x' * 201, '201 characters'), ('Call 9800000002 for this job', 'phone numbers')):
        r = suggest(srv, cid, why)
        assert r.status_code == 400 and say in r.get_json()['error']
    ok(suggest(srv, cid))
    assert 'already' in suggest(srv, cid).get_json()['error']
    c = srv.get_db(); c.execute("UPDATE mandates SET status='closed' WHERE id=?", (J1,)); c.commit(); c.close()
    assert suggest(srv, one(srv, 'Kiran Shah')).status_code == 409


def test_ten_wait_at_most_and_a_mark_can_be_taken_back(srv):
    ids = [one(srv, 'Person %s' % chr(97 + i) * 3) for i in range(11)]
    for i in ids[:10]:
        ok(suggest(srv, i))
    assert 'limit' in suggest(srv, ids[10]).get_json()['error']
    assert ok(cl(srv).post(U + '/remove', json={'candidate_id': ids[0]}))['open'] == 9
    assert cl(srv).post(U + '/remove', json={'candidate_id': ids[0]}).status_code == 404
    ok(suggest(srv, ids[10]))
    assert ids[0] not in [x['id'] for x in rows(srv) if x['ra']]
    # a person who came on the job by another way does not block a place
    c = srv.get_db(); c.execute('UPDATE candidates SET mandate_id=? WHERE id=?', (J1, ids[1])); c.commit(); c.close()
    assert ok(cl(srv).get(U))['open'] == 9
    ok(suggest(srv, ids[0]))


def test_access(srv):
    cid, hidden = one(srv), one(srv, 'Vikram Rao', mid=J2, stage='Called')
    assert ok(suggest(srv, cid))['suggestion']['not_seen_by'] == []
    assert ok(suggest(srv, hidden))['suggestion']['not_seen_by'] == ['ra_riya']   # on a job that is not theirs
    assert [x['id'] for x in rows(srv, RIYA) if x['ra']] == [cid]
    assert answer(srv, hidden, 'not_fit').status_code == 404 and ok(answer(srv, hidden, 'add'))['added'] == 0
    assert answer(srv, cid, 'add', uid=FREE).status_code == 403 and answer(srv, cid, 'add', uid=OADMIN).status_code == 404
    assert answer(srv, cid, 'x').status_code == 400
    for uid in (RIYA, FREE):
        assert suggest(srv, cid, uid=uid).status_code == 403 and cl(srv, uid).get(U).status_code == 403
        assert cl(srv, uid).post(U + '/remove', json={'candidate_id': cid}).status_code == 403
    assert cl(srv, FREE).get(M + 'candidates').status_code == 403
    assert suggest(srv, cid, uid=OADMIN).status_code in (403, 404) and cl(srv, OADMIN).get(U).status_code in (403, 404)
    r = cl(srv, OADMIN).post('/api/ra/mandate/%d/suggestions' % JO, json={'candidate_id': cid, 'reason': WHY})
    assert r.status_code == 404                                              # another company's person
    assert cl(srv, RIYA).get('/api/match/mandate/%d/candidates' % J2).status_code in (403, 404)


def test_matching_works_when_suggestions_fail(srv, monkeypatch):
    from modules import ra_suggest
    cid = one(srv)
    c = srv.get_db(); c.execute('ALTER TABLE ra_suggestions RENAME TO ra_suggestions_x'); c.commit(); c.close()
    try:
        assert [x['id'] for x in rows(srv)] == [cid]
        assert ok(cl(srv).post(M + 'add', json={'candidate_ids': [cid]}))['added'] == 1
    finally:
        c = srv.get_db(); c.execute('ALTER TABLE ra_suggestions_x RENAME TO ra_suggestions'); c.commit(); c.close()


def test_connector_tools_follow_the_write_switch():
    import mcp_server as m
    t = {x['name']: x for x in m.TOOLS}
    assert t['ra_suggest_candidate']['write'] and t['ra_remove_suggestion']['write']
    assert not [n for n in t if 'suggest' in n and 'approve' in n]
