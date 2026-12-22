"""
Call Desk (modules/call_desk.py): roles, who may pick the caller, calls with
deadlines, results, alerts, handover, and the duplicate check on bulk add.

Run:   pytest test_call_desk.py -q
"""
import contextlib
import datetime
import io
import os
import tempfile

import pytest

CO, OTHER = 7101, 7102
ADMIN, OWNER, SRC, CAL, CAL2, PLAIN, FOREIGN = 7201, 7202, 7203, 7204, 7205, 7206, 7207
NAMES = {ADMIN: 'Admin', OWNER: 'Owner', SRC: 'Sourcer', CAL: 'Caller', CAL2: 'Second', PLAIN: 'Plain', FOREIGN: 'Foreign'}
WED_11 = '2026-12-23T11:00:00'


@pytest.fixture(scope='module')
def srv():
    os.environ.setdefault('DATA_DIR', tempfile.mkdtemp(prefix='calldesk_'))
    with contextlib.redirect_stdout(io.StringIO()):
        import server
    server.app.config['TESTING'] = True
    return server


@pytest.fixture()
def w(srv, monkeypatch):
    """A clean company with one position, and a clock the test moves."""
    import modules.call_desk as cd
    clock = {'t': WED_11}
    monkeypatch.setattr(srv, 'ts', lambda: clock['t'])
    c = srv.get_db()
    for t, col in (('call_tasks', 'company_id'), ('call_mandate', 'company_id'), ('call_assign', 'company_id'), ('call_moves', 'company_id'),
                   ('mandate_assignees', 'company_id'), ('notifications', 'company_id'), ('candidates', 'owner_id'),
                   ('mandates', 'owner_id'), ('tenant_settings', 'company_id')):
        c.execute(f'DELETE FROM {t} WHERE {col} IN (?,?)', (CO, OTHER))
    for co in (CO, OTHER):
        c.execute("INSERT OR REPLACE INTO companies (id,name,status,created_at) VALUES (?,?,'active',?)", (co, f'Co{co}', WED_11))
    for u, n in NAMES.items():
        c.execute("INSERT OR REPLACE INTO users (id,username,password_hash,display_name,role,status,company_id,is_company_admin,created_at) "
                  "VALUES (?,?,'x',?,'user','approved',?,?,?)", (u, f'cd_{u}', n, OTHER if u == FOREIGN else CO, 1 if u in (ADMIN, FOREIGN) else 0, WED_11))
    mid = c.execute("INSERT INTO mandates (owner_id,client,role,status,assigned_user_id,created_at) VALUES (?,'Acme','Engineer','active',?,?)",
                    (CO, OWNER, WED_11)).lastrowid
    c.commit(); c.close()

    class W:
        pass
    x = W()
    x.srv, x.cd, x.mid, x.clock = srv, cd, mid, clock

    def cl(uid):
        k = srv.app.test_client()
        with k.session_transaction() as s:
            s['user_id'], s['sv'] = uid, 0
        return k
    x.cl = cl

    def call(uid, method, path, body=None, code=200):
        r = cl(uid).open('/api' + path, method=method, json=body)
        assert r.status_code == code, (r.status_code, r.get_data(as_text=True)[:400])
        return r.get_json()
    x.call = call

    def add(uid, name, phone='', email='', to=None, code=200):
        return call(uid, 'POST', f'/mandates/{to or mid}/candidates/bulk', {'candidates': [{'name': name, 'phone': phone, 'email': email}]}, code)
    x.add = add
    x.q = lambda sql, *p: _q(srv, sql, p)
    x.at = lambda s: clock.__setitem__('t', s)
    x.team = lambda **k: call(OWNER, 'PUT', f'/mandates/{mid}/call-team',
                              dict({'sourcer_ids': [SRC], 'caller_ids': [CAL], 'default_caller_id': CAL}, **k))

    def tick():
        k = srv.get_db()
        try:
            cd.sync(k, CO); cd.alerts(k, CO)
        finally:
            k.close()
    x.tick = tick
    x.notes = lambda uid, kind=None: [r['title'] for r in x.q('SELECT title, kind FROM notifications WHERE user_id=? ORDER BY id', uid)
                                      if kind in (None, r['kind'])]
    return x


def _q(srv, sql, p):
    c = srv.get_db()
    try:
        return [dict(r) for r in c.execute(sql, p).fetchall()]
    finally:
        c.close()


def test_position_to_call_to_result(w):
    """The whole Phase 1 path."""
    t = w.team()
    assert t['sourcer_ids'] == [SRC] and t['default_caller_name'] == 'Caller'
    assert w.notes(SRC) == ['Sourcer: Engineer'] and w.notes(CAL) == ['Caller: Engineer']
    cid = w.add(SRC, 'Asha', '9876543210')['ids'][0]
    d = w.call(CAL, 'GET', '/call-desk/mine')
    assert [c['candidate']['name'] for c in d['calls']] == ['Asha']
    c = d['calls'][0]
    assert c['due_at'] == '2026-12-23T15:00:00' and c['kind'] == 'first' and c['sourcer'] == 'Sourcer' and not c['late']
    assert w.call(OWNER, 'GET', '/call-desk/mine')['calls'] == []
    r = w.call(CAL, 'POST', f"/call-desk/tasks/{c['id']}/outcome", {'outcome': 'interested', 'note': '12 LPA, 30 days'})
    assert r['stage'] == 'Interested' and not r['was_late']
    assert 'Interested: Asha' in w.notes(OWNER)
    w.tick()
    assert w.call(CAL, 'GET', '/call-desk/mine')['calls'] == []      # not asked to call again
    p = w.call(OWNER, 'GET', f'/candidates/{cid}/calls')
    assert p['history'][0]['outcome_note'] == '12 LPA, 30 days' and p['sourcer']['name'] == 'Sourcer' and p['open'] is None
    w.call(CAL, 'POST', f"/call-desk/tasks/{c['id']}/outcome", {'outcome': 'no_answer'}, 409)


def test_old_profiles_get_calls_only_when_asked(w):
    w.add(OWNER, 'Old One')
    w.at('2026-12-23T12:00:00')
    assert w.team()['waiting'] == 1
    assert w.call(CAL, 'GET', '/call-desk/mine')['calls'] == []
    w.team(include_existing=True)
    assert len(w.call(CAL, 'GET', '/call-desk/mine')['calls']) == 1


def test_profiles_that_came_while_there_was_no_caller_are_not_lost(w):
    w.team(); w.team(caller_ids=[], default_caller_id=0)
    w.add(SRC, 'Gap')
    assert w.q('SELECT COUNT(*) n FROM call_tasks WHERE company_id=?', CO)[0]['n'] == 0
    w.team()
    assert [c['candidate']['name'] for c in w.call(CAL, 'GET', '/call-desk/mine')['calls']] == ['Gap']


def test_interested_from_elsewhere_makes_a_call(w):
    w.team()
    cid = w.add(SRC, 'Ravi')['ids'][0]
    t = w.call(CAL, 'GET', '/call-desk/mine')['calls'][0]
    w.call(CAL, 'POST', f"/call-desk/tasks/{t['id']}/outcome", {'outcome': 'call_back', 'due_at': '2026-12-24T11:30'})
    t = w.call(CAL, 'GET', '/call-desk/mine')['calls'][0]
    assert t['kind'] == 'scheduled' and t['due_at'] == '2026-12-24T11:30:00' and t['past'][0]['label'] == 'Call back later'
    w.call(CAL, 'POST', f"/call-desk/tasks/{t['id']}/outcome", {'outcome': 'wrong_number'})
    assert 'Wrong number: Ravi' in w.notes(SRC)
    w.at('2026-12-23T12:00:00')
    w.call(OWNER, 'POST', f'/candidates/{cid}/stage', {'stage': 'Interested'})
    assert [c['kind'] for c in w.call(CAL, 'GET', '/call-desk/mine')['calls']] == ['interested']


def test_leaving_the_position_or_a_no_drops_the_call(w):
    w.team()
    a, b = w.add(SRC, 'A')['ids'][0], w.add(SRC, 'B')['ids'][0]
    w.tick()
    w.call(OWNER, 'POST', f'/candidates/{a}/stage', {'stage': 'Not Interested'})
    c = w.srv.get_db(); c.execute('DELETE FROM candidates WHERE id=?', (b,)); c.commit(); c.close()
    w.tick()
    assert {r['status'] for r in w.q('SELECT status FROM call_tasks WHERE company_id=?', CO)} == {'cancelled'}


def test_result_rules(w):
    w.team(); w.add(SRC, 'A')
    tid = w.call(CAL, 'GET', '/call-desk/mine')['calls'][0]['id']
    u = f'/call-desk/tasks/{tid}/outcome'
    assert 'Choose' in w.call(CAL, 'POST', u, {}, 400)['error']
    assert 'reason' in w.call(CAL, 'POST', u, {'outcome': 'not_interested'}, 400)['error']
    w.call(CAL, 'POST', u, {'outcome': 'call_back'}, 400)
    w.call(CAL, 'POST', u, {'outcome': 'call_back', 'due_at': '2026-12-22T10:00'}, 400)
    w.call(CAL, 'POST', u, {'outcome': 'call_back', 'due_at': '2026-02-31T10:00'}, 400)
    w.call(SRC, 'POST', u, {'outcome': 'no_answer'}, 403)
    w.call(PLAIN, 'POST', u, {'outcome': 'no_answer'}, 404)
    w.call(FOREIGN, 'POST', u, {'outcome': 'no_answer'}, 404)
    assert w.q('SELECT status FROM call_tasks WHERE id=?', tid) == [{'status': 'open'}]
    assert w.call(CAL, 'POST', u, {'outcome': 'not_interested', 'note': 'Pune only'})['stage'] == 'Not Interested'


def test_a_no_never_pulls_back_someone_who_joined(w):
    w.team(); cid = w.add(SRC, 'A')['ids'][0]
    tid = w.call(CAL, 'GET', '/call-desk/mine')['calls'][0]['id']
    c = w.srv.get_db(); c.execute("UPDATE candidates SET stage='Offer Released' WHERE id=?", (cid,)); c.commit(); c.close()
    assert w.call(CAL, 'POST', f'/call-desk/tasks/{tid}/outcome', {'outcome': 'not_interested', 'note': 'no thanks'})['stage'] == 'Offer Released'


def test_no_answer_tries_three_times_then_tells_the_owner(w):
    w.team(); w.add(SRC, 'A')
    for i in range(3):
        t = w.call(CAL, 'GET', '/call-desk/mine')['calls'][0]
        r = w.call(CAL, 'POST', f"/call-desk/tasks/{t['id']}/outcome", {'outcome': 'no_answer'})
        assert bool(r['next_due_at']) == (i < 2)
    assert 'No answer after 3 calls: A' in w.notes(OWNER)
    w.tick()
    assert w.call(CAL, 'GET', '/call-desk/mine')['calls'] == []


def test_late_then_escalated_once(w):
    w.team(); w.add(SRC, 'A'); w.tick()
    w.at('2026-12-23T15:10:00'); w.tick()
    assert w.notes(CAL, 'call_late') == []
    w.at('2026-12-23T15:20:00'); w.tick(); w.tick()
    assert w.notes(CAL, 'call_late') == ['Late: call A'] and w.notes(OWNER, 'call_missed') == []
    w.at('2026-12-23T16:05:00'); w.tick(); w.tick()
    assert w.notes(OWNER, 'call_missed') == ['Caller missed 1 call'] == w.notes(ADMIN, 'call_missed')
    t = w.call(CAL, 'GET', '/call-desk/mine')['calls'][0]
    assert t['late']
    cid = t['candidate']['id']                                   # a late call cannot simply be pushed ahead
    w.call(CAL, 'POST', f'/candidates/{cid}/calls', {'due_at': '2026-12-24T11:00'}, 409)
    assert w.call(CAL, 'POST', f"/call-desk/tasks/{t['id']}/outcome", {'outcome': 'no_answer'})['was_late']
    people = {p['name']: p for p in w.call(ADMIN, 'GET', '/call-desk/team')['people']}
    assert people['Caller']['done'] == 1 and people['Caller']['done_late'] == 1 and people['Caller']['open'] == 1


def test_working_hours(w):
    f = lambda s, h: w.cd._iso(w.cd.add_work_hours(datetime.datetime.fromisoformat(s), h, w.cd.DEFAULTS))
    assert f('2026-12-23T18:00:00', 4) == '2026-12-24T13:00:00'
    assert f('2026-12-23T06:00:00', 4) == '2026-12-23T14:00:00'
    assert f('2026-12-26T18:30:00', 1) == '2026-12-28T10:30:00'      # Saturday evening -> Monday
    assert f('2026-12-27T12:00:00', 9) == '2026-12-28T19:00:00'


def test_who_may_pick_the_caller(w):
    w.team()
    c = f'/mandates/{w.mid}/call-team'
    w.call(SRC, 'PUT', c, {'sourcer_ids': [], 'caller_ids': []}, 403)
    w.call(CAL, 'PUT', c + '/caller', {'caller_id': CAL2}, 403)
    w.call(PLAIN, 'PUT', c + '/caller', {'caller_id': PLAIN}, 404)
    w.call(OWNER, 'PUT', c + '/caller', {'caller_id': FOREIGN}, 400)
    cid = w.add(SRC, 'A')['ids'][0]
    w.tick()
    assert w.call(SRC, 'PUT', f'/candidates/{cid}/caller', {'caller_id': CAL2})['caller']['name'] == 'Second'
    assert w.call(CAL, 'GET', '/call-desk/mine')['calls'] == []
    t = w.call(CAL2, 'GET', '/call-desk/mine')['calls'][0]
    w.call(CAL2, 'POST', f"/call-desk/tasks/{t['id']}/outcome", {'outcome': 'call_back', 'due_at': '2026-12-24T12:00'})
    assert 'already been contacted' in w.call(SRC, 'PUT', f'/candidates/{cid}/caller', {'caller_id': CAL}, 403)['error']
    w.call(OWNER, 'PUT', f'/candidates/{cid}/caller', {'caller_id': CAL})
    assert w.call(CAL, 'GET', '/call-desk/mine')['calls'][0]['past'][0]['by'] == 'Second'


def test_sourcer_changes_default_but_contacted_people_stay(w):
    w.team()
    w.add(SRC, 'Spoken'); w.add(SRC, 'Fresh')
    t = [c for c in w.call(CAL, 'GET', '/call-desk/mine')['calls'] if c['candidate']['name'] == 'Spoken'][0]
    w.call(CAL, 'POST', f"/call-desk/tasks/{t['id']}/outcome", {'outcome': 'call_back', 'due_at': '2026-12-24T12:00'})
    w.call(SRC, 'PUT', f'/mandates/{w.mid}/call-team/caller', {'caller_id': CAL2})
    w.add(SRC, 'New')
    names = lambda u: sorted(c['candidate']['name'] for c in w.call(u, 'GET', '/call-desk/mine')['calls'])
    assert names(CAL) == ['Spoken'] and names(CAL2) == ['Fresh', 'New']


def test_handover_moves_everything_and_closes_access(w):
    w.team(); cid = w.add(SRC, 'A')['ids'][0]
    w.tick(); w.at('2026-12-23T16:30:00'); w.tick()
    assert w.call(ADMIN, 'GET', f'/call-desk/handover?from_user={CAL}')['positions'][0]['open'] == 1
    mv = {'from_user': CAL, 'moves': [{'mandate_id': w.mid, 'to_user': CAL2}]}
    w.call(CAL, 'POST', '/call-desk/handover', mv, 403)
    w.call(ADMIN, 'POST', '/call-desk/handover', dict(mv, moves=[{'mandate_id': w.mid, 'to_user': FOREIGN}]), 400)
    assert w.call(OWNER, 'POST', '/call-desk/handover', mv) == {'ok': True, 'positions': 1, 'calls': 1}
    t = w.call(CAL2, 'GET', '/call-desk/mine')['calls'][0]
    assert not t['late'] and t['due_at'] > '2026-12-23T16:30:00'      # not born late
    assert w.call(CAL, 'GET', '/call-desk/mine')['calls'] == []
    w.call(CAL, 'GET', f'/candidates/{cid}/calls', code=404)
    w.call(CAL, 'GET', f'/candidates/{cid}', code=404)
    assert w.call(CAL2, 'GET', f'/candidates/{cid}/calls')['moves'][0]['from'] == 'Caller'
    assert w.call(OWNER, 'GET', f'/mandates/{w.mid}/call-team')['default_caller_id'] == CAL2
    assert w.notes(CAL2, 'call_given') == ['Handed over from Caller']


def test_caller_who_left_leaves_no_silent_calls(w):
    w.team(); w.add(SRC, 'A'); w.tick()
    c = w.srv.get_db(); c.execute("UPDATE users SET status='disabled' WHERE id=?", (CAL,)); c.commit(); c.close()
    w.tick(); w.tick()
    assert w.notes(OWNER, 'call_nocaller') == ['No caller for Engineer']
    assert w.call(OWNER, 'GET', '/call-desk/team')['calls'][0]['caller'] == ''


def test_dropping_a_caller_moves_calls_but_keeps_someone_an_admin_put_there(w):
    w.call(ADMIN, 'PUT', f'/access/mandates/{w.mid}/assignees', {'user_ids': [OWNER, PLAIN], 'primary_user_id': OWNER})
    w.team(caller_ids=[CAL, PLAIN]); w.add(SRC, 'A'); w.tick()
    w.team(caller_ids=[CAL2], default_caller_id=CAL2)
    assert len(w.call(CAL2, 'GET', '/call-desk/mine')['calls']) == 1
    act = {r['user_id'] for r in w.q('SELECT user_id FROM mandate_assignees WHERE mandate_id=? AND is_active=1', w.mid)}
    assert act == {OWNER, SRC, CAL2, PLAIN}


def test_closed_position_is_quiet(w):
    w.team(); w.add(SRC, 'A'); w.tick()
    c = w.srv.get_db(); c.execute("UPDATE mandates SET status='hold' WHERE id=?", (w.mid,)); c.commit(); c.close()
    w.at('2026-12-24T18:00:00'); w.tick()
    assert w.notes(CAL, 'call_late') == [] and w.call(CAL, 'GET', '/call-desk/mine')['calls'] == []


def test_bulk_add_skips_the_same_person(w):
    c = w.srv.get_db()
    m2 = c.execute("INSERT INTO mandates (owner_id,client,role,status,assigned_user_id,created_at) VALUES (?,'B','Second job','active',?,?)",
                   (CO, OWNER, WED_11)).lastrowid
    c.commit(); c.close()
    assert w.add(OWNER, 'Asha', '+91 98765-43210', 'asha@x.com')['added'] == 1
    r = w.add(OWNER, 'Asha K', '9876543210')
    assert r['added'] == 0 and r['skipped'][0]['reason'] == 'Already on this position'
    assert w.add(OWNER, 'Asha K', '', 'ASHA@x.com')['added'] == 0
    assert w.add(OWNER, 'Other', '9999943210')['added'] == 1          # same last 4 digits only
    r = w.add(OWNER, 'Asha', '9876543210', to=m2)
    assert r['added'] == 1 and r['already_known'][0]['also_on'] == 1
    r = w.call(OWNER, 'POST', f'/mandates/{w.mid}/candidates/bulk', {'candidates': [{'name': 'X', 'phone': '9000000001'}, {'name': 'X', 'phone': '9000000001'}]})
    assert (r['added'], len(r['skipped'])) == (1, 1)


def test_settings_and_page(w):
    w.call(CAL, 'PUT', '/call-desk/settings', {'sla_hours': 2}, 403)
    w.call(ADMIN, 'PUT', '/call-desk/settings', {'sla_hours': 0}, 400)
    assert w.call(ADMIN, 'PUT', '/call-desk/settings', {'sla_hours': 2})['settings']['sla_hours'] == 2
    w.team(); w.add(SRC, 'A')
    assert w.call(CAL, 'GET', '/call-desk/mine')['calls'][0]['due_at'] == '2026-12-23T13:00:00'
    assert w.call(CAL, 'GET', '/call-desk/count') == {'ok': True, 'today': 1, 'late': 0}
    assert b'Call Desk' in w.cl(CAL).get('/call-desk').data
    assert w.srv.app.test_client().get('/call-desk').status_code == 302
