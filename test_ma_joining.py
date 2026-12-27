"""Memory Agent, Wave 2A: calls from the offer to the joining day. Made-up people and clients only."""

import json

import pytest

from test_ma_points import ans, fresh, person, view  # noqa: F401
from test_ra_search import ADMIN, CO, FREE, J1, J2, JO, OADMIN, OTHER, RIYA, cl, ok, srv  # noqa: F401
from test_sa_check import q

U, MINE = '/api/ma/joining', '/api/joining-calls'


@pytest.fixture(autouse=True)
def clean(srv, fresh, monkeypatch):
    for t in ('ma_joining_settings', 'ma_joinings', 'ma_joining_calls'):
        q(srv, 'DELETE FROM ' + t)
    q(srv, 'DELETE FROM reminders WHERE owner_id IN (?,?)', CO, OTHER)
    q(srv, "UPDATE users SET status='approved' WHERE id=?", RIYA)
    monkeypatch.setattr(srv, 'ts', lambda: srv._day + 'T10:00:00')
    srv._day = '2027-01-01'


def day(srv, d):
    srv._day = d
    sync(srv)


def sync(srv):
    from modules import ma_joining
    c = srv.get_db()
    ma_joining.tick(c); c.close()


def start(srv, **kw):
    return ok(cl(srv).post(U + '/settings', json=dict({'on': True}, **kw)))


def offered(srv, joining='2027-03-02', name='Asha Verma', mid=J1, **kw):
    """The stage is set to Placed the way every screen does it: the row and the history."""
    cid = person(srv, name, 'Interview Inprocess', mid, joining_date=joining, **kw)
    move(srv, cid, 'Placed')
    return cid


def move(srv, cid, to):
    old = q(srv, 'SELECT stage FROM candidates WHERE id=?', cid)[0][0]
    q(srv, 'UPDATE candidates SET stage=? WHERE id=?', to, cid)
    q(srv, 'INSERT INTO stage_history (candidate_id, from_stage, to_stage, created_at) VALUES (?,?,?,?)', cid, old, to, srv.ts())
    sync(srv)


def calls(srv, cid, status='planned'):
    return [r[0] for r in q(srv, 'SELECT k.due_date FROM ma_joining_calls k JOIN ma_joinings j ON j.id=k.joining_id WHERE j.candidate_id=? AND k.status=? ORDER BY k.due_date', cid, status)]


def tasks(srv, cid, done=0):
    return [r['due_at'][:10] for r in q(srv, "SELECT due_at FROM reminders WHERE candidate_id=? AND auto_rule LIKE 'ma_join:%' AND done=? ORDER BY due_at", cid, done)]


def one(srv, v='all'):
    p = ok(cl(srv).get(U + '?view=' + v))['people']
    return p[0] if p else None


def res(srv, uid=ADMIN, call=None, url=U + '/calls/', **kw):
    return cl(srv, uid).post('%s%d/result' % (url, call or one(srv)['next_call']['call_id']), json=dict({'outcome': 'spoke'}, **kw))


FIRST = ['2027-01-15', '2027-01-29', '2027-02-12', '2027-02-23', '2027-02-27', '2027-03-02']


def test_the_example_of_the_brief(srv):
    start(srv)
    cid = offered(srv)
    assert calls(srv, cid) == FIRST == tasks(srv, cid)
    day(srv, '2027-01-15'); ok(res(srv, resigned='yes', date_ok='yes', other_offer='none'))
    day(srv, '2027-01-29'); ok(res(srv))
    srv._day = '2027-02-01'
    q(srv, "UPDATE candidates SET joining_date='2027-03-16' WHERE id=?", cid); sync(srv)
    assert calls(srv, cid, 'done') == FIRST[:2] == tasks(srv, cid, 1)
    assert calls(srv, cid) == ['2027-02-12', '2027-02-26', '2027-03-09', '2027-03-13', '2027-03-16'] == tasks(srv, cid)
    assert one(srv)['risks'] == ['The joining date moved from 2 Mar 2027 to 16 Mar 2027']


def test_nothing_before_start_and_old_offers_stay_out(srv):
    old, near = offered(srv, '', 'Old Person'), offered(srv, '2027-02-01', 'Near Person')
    past = offered(srv, '2026-06-01', 'Past Person')
    d = ok(cl(srv).get(U))
    assert not d['on'] and [p['name'] for p in d['preview']] == ['Near Person'] and d['left_out'] == 2 and q(srv, 'SELECT COUNT(*) FROM ma_joinings')[0][0] == 0
    srv._day = '2027-01-05'
    start(srv)
    assert calls(srv, near) == ['2027-01-15', '2027-01-25', '2027-01-29', '2027-02-01'] and calls(srv, old) == calls(srv, past) == []
    assert view(srv)['total'] == 0
    q(srv, "UPDATE candidates SET joining_date='2027-02-20' WHERE id=?", old); sync(srv)        # the date is saved now: taken in
    assert calls(srv, old)[-1] == '2027-02-20'


def test_a_second_sync_writes_nothing(srv):
    start(srv); offered(srv); offered(srv, '', 'Bela Shah')
    from modules import ma_joining
    snap = lambda: [[tuple(r) for r in q(srv, 'SELECT * FROM ' + t)] for t in ('ma_joinings', 'ma_joining_calls', 'reminders', 'ma_points', 'ma_point_log')]
    a = snap(); sync(srv)
    c = srv.get_db()
    with srv.app.test_request_context():
        assert ma_joining._ops(c, CO) == []
    c.close()
    assert snap() == a


def test_without_a_joining_date_the_admin_is_asked_once(srv):
    start(srv)
    cid = offered(srv, '')
    assert calls(srv, cid) == ['2027-01-15'] and one(srv)['need'] == 'joining date'
    p = view(srv)['points']
    assert len(p) == 1 and 'no joining date' in p[0]['text']
    j = one(srv)['id']
    assert cl(srv).post('%s/%d' % (U, j), json={'joining_date': '2026-12-01'}).status_code == 400
    assert cl(srv).post('%s/%d' % (U, j), json={'joining_date': '2027-03-02', 'via': 'claude'}).status_code == 403
    ok(cl(srv).post('%s/%d' % (U, j), json={'joining_date': '2027-03-02'}))
    assert calls(srv, cid) == FIRST and view(srv)['total'] == 0 and view(srv, 'closed')['points'][0]['status'] == 'Out of date'
    assert one(srv)['risks'] == []                                         # a first date is not a moved date
    ok(cl(srv).post('%s/%d' % (U, j), json={'offer_date': '2026-12-28'}))
    assert calls(srv, cid)[0] == '2027-01-11'


def test_joined_only_after_a_yes(srv):
    start(srv)
    cid = offered(srv)
    day(srv, '2027-03-02')
    p = view(srv)['points']
    assert len(p) == 1 and p[0]['new_value'] == 'Joined' and 'warnings' not in p[0]
    assert q(srv, 'SELECT stage FROM candidates WHERE id=?', cid)[0][0] == 'Placed'
    r = ans(srv, {'number': p[0]['number'], 'name': 'Asha Verma', 'new_value': 'Joined', 'answer': 'yes'})[0]
    assert r['changed']
    sync(srv)
    assert q(srv, 'SELECT stage FROM candidates WHERE id=?', cid)[0][0] == 'Joined' and calls(srv, cid) == tasks(srv, cid) == [] and one(srv) is None


def test_no_on_the_joining_day_asks_again_for_a_new_date(srv):
    start(srv)
    cid = offered(srv)
    day(srv, '2027-03-02')
    p = view(srv)['points'][0]
    ans(srv, {'number': p['number'], 'name': 'Asha Verma', 'new_value': 'Joined', 'answer': 'no'})
    day(srv, '2027-03-03')
    assert view(srv)['total'] == 0 and one(srv)['need'] == 'did they join'
    q(srv, "UPDATE candidates SET joining_date='2027-03-10' WHERE id=?", cid)
    day(srv, '2027-03-04')
    assert view(srv)['total'] == 0
    day(srv, '2027-03-10')
    assert view(srv)['total'] == 1
    q(srv, "UPDATE candidates SET joining_date='2027-03-20' WHERE id=?", cid); sync(srv)      # moved before the answer
    assert view(srv)['total'] == 0


def test_leaving_the_process_stops_the_calls(srv):
    start(srv)
    cid = offered(srv)
    day(srv, '2027-01-15'); ok(res(srv, resigned='no'))
    move(srv, cid, 'Not Interested')
    assert calls(srv, cid) == tasks(srv, cid) == [] and len(calls(srv, cid, 'done')) == 1 and one(srv) is None
    day(srv, '2027-02-01'); q(srv, "UPDATE candidates SET joining_date='2027-04-01' WHERE id=?", cid)
    move(srv, cid, 'Placed')                                               # a new offer starts a new count, without the old risks
    p = one(srv)
    assert p['offer_date'] == '2027-02-01' and p['risks'] == [] and calls(srv, cid)[0] == '2027-02-15'
    q(srv, 'DELETE FROM candidates WHERE id=?', cid); sync(srv)
    assert not q(srv, 'SELECT 1 FROM ma_joinings') and not q(srv, 'SELECT 1 FROM ma_joining_calls') and tasks(srv, cid) == []


def test_risks_and_try_again(srv):
    start(srv)
    cid = offered(srv)
    day(srv, '2027-01-15')
    r = ok(res(srv, resigned='no', other_offer='counter', date_ok='yes', note='Wants 18 LPA, call 9000000000'))
    assert r['risks'] == ['Resignation is not given', 'Counter offer'] and r['next_call'] == '2027-01-29'
    note = q(srv, "SELECT note FROM ma_joining_calls WHERE status='done'")[0][0]
    assert '9000000000' not in note and '18' not in note
    day(srv, '2027-01-29')
    assert ok(res(srv, outcome='no_answer', resigned='yes'))['next_call'] == '2027-01-30'       # try again tomorrow
    day(srv, '2027-01-30')
    r = ok(res(srv, outcome='no_answer'))
    assert 'No answer twice' in r['risks'] and 'Resignation is not given' in r['risks'] and r['next_call'] == '2027-02-12'
    day(srv, '2027-02-12')
    assert ok(res(srv, resigned='yes', other_offer='none'))['risks'] == []
    assert calls(srv, cid) == FIRST[3:] == tasks(srv, cid)


def test_a_new_date_from_a_call(srv):
    start(srv)
    cid = offered(srv)
    jd = lambda: q(srv, 'SELECT joining_date FROM candidates WHERE id=?', cid)[0][0]
    day(srv, '2027-01-15')
    k = one(srv)['next_call']['call_id']
    say = dict(call=k, via='claude', name='Asha Verma', date_ok='no', new_date='2027-03-16')
    assert res(srv, **say).status_code == 400                              # the words are missing
    assert res(srv, **dict(say, name='Bela Shah', user_words='x')).status_code == 409
    r = ok(res(srv, **dict(say, user_words='Asha says 16 March')))
    assert jd() == '2027-03-02' and r['point'] and r['risks'] == ['The person says the joining date is not right: 16 Mar 2027']
    assert ans(srv, {'number': r['point'], 'name': 'Asha Verma', 'new_value': '2027-03-16', 'answer': 'yes'})[0]['changed']
    sync(srv)
    assert jd() == '2027-03-16' and one(srv)['risks'] == ['The joining date moved from 2 Mar 2027 to 16 Mar 2027']
    day(srv, '2027-01-29')
    assert ok(res(srv, date_ok='no', new_date='2027-03-20'))['joining_date'] == '2027-03-20' == jd()      # the admin on the screen


def test_late_calls_done_tasks_and_corrections(srv):
    start(srv)
    cid = offered(srv)
    day(srv, '2027-01-30')
    p = one(srv, 'today')
    assert [c['status'] for c in p['calls'][:3]] == ['late', 'late', 'planned']
    far = p['calls'][-1]['call_id']
    assert res(srv, call=far).status_code == 409                           # not a call that is still far away
    rid = q(srv, "SELECT id FROM reminders WHERE candidate_id=? AND due_at LIKE '2027-01-15%'", cid)[0][0]
    ok(cl(srv).post('/api/reminders/%d/done' % rid))
    assert one(srv)['next_call']['status'] == 'result missing'
    late = p['calls'][1]['call_id']
    ok(res(srv, call=late, resigned='no'))
    assert calls(srv, cid, 'missed') == ['2027-01-15'] and calls(srv, cid) == FIRST[2:]
    ok(res(srv, call=late, resigned='yes'))                                # a correction
    k = q(srv, 'SELECT * FROM ma_joining_calls WHERE id=?', late)[0]
    assert k['resigned'] == 'yes' and json.loads(k['earlier'])['resigned'] == 'no' and one(srv)['risks'] == []


def test_the_caller_sees_only_their_calls(srv):
    start(srv)
    a, b = offered(srv), offered(srv, name='Bela Shah')                    # J1 is a job of Riya
    r = cl(srv, RIYA)
    seen = lambda: [x['candidate_name'] for x in ok(r.get('/api/reminders'))['reminders'] if x['note'].startswith('Joining call')]
    assert ok(r.get(MINE))['calls'] == [] and seen() == []
    k = one(srv)['next_call']['call_id']
    assert r.post('%s/%d/result' % (MINE, k), json={'outcome': 'spoke'}).status_code == 404
    rid = q(srv, "SELECT id FROM reminders WHERE candidate_id=? AND done=0", a)[0][0]
    assert r.post('/api/reminders/%d/edit' % rid, json={'note': 'x'}).status_code in (403, 404)
    j = next(p for p in ok(cl(srv).get(U))['people'] if p['name'] == 'Bela Shah')
    ok(cl(srv).post('%s/%d' % (U, j['id']), json={'caller_id': RIYA}))
    m = ok(r.get(MINE))['calls']
    assert [x['name'] for x in m] == ['Bela Shah'] and set(seen()) == {'Bela Shah'} and not {'fee', 'offered_ctc', 'risks'} & set(m[0])
    x = ok(r.post('%s/%d/result' % (MINE, m[0]['call_id']), json={'outcome': 'spoke', 'resigned': 'no', 'date_ok': 'no', 'new_date': '2027-03-09'}))
    assert 'risks' not in x and 'waits for a yes' in x['note'] and q(srv, 'SELECT joining_date FROM candidates WHERE id=?', b)[0][0] == '2027-03-02'
    ok(cl(srv).post(U + '/settings', json={'caller_id': RIYA}))
    assert len(ok(r.get(MINE))['calls']) == 2
    q(srv, "UPDATE users SET status='disabled' WHERE id=?", RIYA); sync(srv)                    # a member who left: back to the admin
    assert {t[0] for t in q(srv, "SELECT assigned_to FROM ma_joining_calls WHERE status='planned'")} == {ADMIN}


def test_who_may_see(srv):
    start(srv); offered(srv)
    p = one(srv)
    k, j = p['next_call']['call_id'], p['id']
    for uid in (RIYA, FREE):
        c = cl(srv, uid)
        assert {x.status_code for x in (c.get(U), c.post(U + '/settings', json={'on': False}), c.post('%s/%d' % (U, j), json={}), c.post('%s/calls/%d/result' % (U, k), json={'outcome': 'spoke'}))} == {403}
    assert cl(srv, FREE).get(MINE).status_code == 403 and cl(srv).post(U + '/settings', json={'caller_id': FREE}).status_code == 400
    o = cl(srv, OADMIN)
    assert not ok(o.get(U))['on'] and o.post('%s/calls/%d/result' % (U, k), json={'outcome': 'spoke'}).status_code == 404 and o.post('%s/%d' % (U, j), json={}).status_code == 404
    assert cl(srv).post(U + '/settings', json={'on': False, 'via': 'claude'}).status_code == 403


def test_other_companies_get_nothing(srv):
    start(srv)
    x = offered(srv, mid=JO, co=OTHER)
    assert calls(srv, x) == tasks(srv, x) == []


def test_switch_off_and_on(srv):
    start(srv)
    cid = offered(srv)
    day(srv, '2027-01-15'); ok(res(srv))
    ok(cl(srv).post(U + '/settings', json={'on': False}))
    assert calls(srv, cid) == tasks(srv, cid) == [] and calls(srv, cid, 'done') == FIRST[:1]
    start(srv)
    assert calls(srv, cid) == FIRST[1:] == tasks(srv, cid)


def test_stage_change_works_when_joining_calls_fail(srv, monkeypatch):
    from modules import ma_joining
    start(srv)
    monkeypatch.setattr(ma_joining, '_ops', lambda *a: 1 / 0)
    cid = person(srv)
    ok(cl(srv).post('/api/candidates/%d/stage' % cid, json={'stage': 'Placed'}))
    sync(srv)                                                              # logs, does not raise
    assert q(srv, 'SELECT stage FROM candidates WHERE id=?', cid)[0][0] == 'Placed'


def test_daily_read_and_tools(srv):
    t = lambda: ok(cl(srv).get('/api/ma/today'))
    assert t()['joining_calls'].startswith('off') and t()['joinings'] == []
    start(srv); offered(srv)
    assert t()['joining_calls'] == 'on' and t()['joinings'] == []
    day(srv, '2027-01-15')
    x = t()['joinings'][0]
    assert x['call']['status'] == 'due today' and 'phone' not in x
    import mcp_server
    tools = {x['name']: bool(x.get('write')) for x in mcp_server.TOOLS}
    assert tools['ma_read_joining_calls'] is False and tools['ma_save_call_result'] is True
