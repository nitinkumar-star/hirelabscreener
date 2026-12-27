"""Memory Agent, Wave 1A: points, answers, changes, Undo and the daily read. Made-up people and clients only."""

import json

import pytest

from test_ra_search import ADMIN, CO, FREE, J1, J2, JO, OADMIN, OTHER, RIYA, cl, ok, srv  # noqa: F401
from test_sa_check import q

MAIL = {'source': 'email', 'date': '2026-12-15', 'message_id': '<m1@example.com>', 'from_company': 'hr@demo-client.example', 'quote': 'Thanks, we have received the CV.'}


@pytest.fixture(autouse=True)
def fresh(srv):
    c = srv.get_db()
    for t in ('ma_points', 'ma_point_log', 'ma_runs', 'interviews'):
        c.execute('DELETE FROM ' + t)
    c.execute('DELETE FROM stage_history WHERE candidate_id IN (SELECT id FROM candidates WHERE owner_id IN (?,?))', (CO, OTHER))
    c.execute('DELETE FROM candidate_reasons WHERE owner_id=?', (CO,))
    c.execute('DELETE FROM candidates WHERE owner_id IN (?,?)', (CO, OTHER))
    c.execute("UPDATE mandates SET status='active' WHERE id IN (?,?,?)", (J1, J2, JO))
    c.commit(); c.close()


def person(srv, name='Asha Verma', stage='Interested', mid=J1, co=CO, **kw):
    f = dict(name=name, stage=stage, mandate_id=mid, owner_id=co, created_at=srv.ts(), updated_at=srv.ts(), **kw)
    c = srv.get_db()
    i = c.execute('INSERT INTO candidates (%s) VALUES (%s)' % (','.join(f), ','.join('?' * len(f))), list(f.values())).lastrowid
    c.commit(); c.close()
    return i


def pt(**kw):
    return dict({'type': 'stage', 'change': 'stage', 'new_value': 'Shared with Client', 'text': 'The CV went to the client on 15 Dec. Move to Shared with Client?', 'proof': MAIL}, **kw)


def add(srv, *points, uid=ADMIN, **kw):
    return ok(cl(srv, uid).post('/api/ma/points', json=dict({'points': list(points), 'via': 'claude'}, **kw)))


def one(srv, **kw):
    r = add(srv, pt(**kw))['results'][0]
    assert r['saved'], r
    return r


def ans(srv, *items, words='1 yes', **kw):
    return ok(cl(srv).post('/api/ma/points/answer', json=dict({'items': list(items), 'user_words': words, 'confirmed': True, 'via': 'claude'}, **kw)))['results']


def yes(srv, number, name='Asha Verma', new='Shared with Client', **kw):
    return ans(srv, dict({'number': number, 'name': name, 'new_value': new, 'answer': 'yes'}, **kw))[0]


def stage(srv, cid):
    return q(srv, 'SELECT stage FROM candidates WHERE id=?', cid)[0]['stage']


def view(srv, v='waiting', uid=ADMIN):
    return ok(cl(srv, uid).get('/api/ma/points?view=' + v))


def undo(srv, number):
    return cl(srv).post('/api/ma/points/%d/undo' % q(srv, 'SELECT id FROM ma_points WHERE company_id=? AND number=?', CO, int(number[3:]))[0]['id'], json={})


def test_stage_change_only_after_yes_with_proof(srv):
    cid = person(srv)
    n = one(srv, candidate_id=cid, name='Asha Verma')['number']
    assert stage(srv, cid) == 'Interested'
    p = view(srv)['points'][0]
    assert (p['now'], p['new_value'], p['proof']['date']) == ('Interested', 'Shared with Client', '2026-12-15')
    assert p['proof']['from_company'] == 'demo-client.example'
    r = yes(srv, n)
    assert r['changed'] and stage(srv, cid) == 'Shared with Client'
    h = q(srv, 'SELECT * FROM stage_history WHERE candidate_id=?', cid)
    assert len(h) == 1 and h[0]['from_stage'] == 'Interested' and '2026-12-15' in h[0]['note'] and n in h[0]['note']
    d = view(srv, 'changed')['points'][0]
    assert d['answered']['words'] == '1 yes' and d['answered']['via'] == 'claude' and d['can_undo']


def test_same_email_twice_is_one_point(srv):
    cid = person(srv)
    n = one(srv, candidate_id=cid)['number']
    r = add(srv, pt(candidate_id=cid))['results'][0]
    assert not r['saved'] and r['number'] == n and r['result'] == 'already waiting'
    add(srv, pt(candidate_id=cid, proof=dict(MAIL, message_id='<m2@example.com>', date='2026-12-16')))
    assert view(srv)['total'] == 1 and len(view(srv)['points'][0]['proofs']) == 2


def test_no_stays_closed_without_newer_proof(srv):
    cid = person(srv)
    n = one(srv, candidate_id=cid)['number']
    ans(srv, {'number': n, 'name': 'Asha Verma', 'new_value': 'Shared with Client', 'answer': 'no'})
    for proof in (MAIL, dict(MAIL, message_id='<m0@example.com>', date='2026-12-10'), {'source': 'ats'}):
        assert 'closed before (No)' in add(srv, pt(candidate_id=cid, proof=proof))['results'][0]['result']
    assert one(srv, candidate_id=cid, proof=dict(MAIL, message_id='<m3@example.com>', date='2026-12-20'))['number'] != n


def test_later_and_out_of_date(srv):
    cid = person(srv)
    n = one(srv, candidate_id=cid)['number']
    bad = ans(srv, {'number': n, 'name': 'Asha Verma', 'new_value': 'Shared with Client', 'answer': 'later', 'later_date': '2020-01-01'})[0]
    assert bad['result'] == 'refused'
    ans(srv, {'number': n, 'name': 'Asha Verma', 'new_value': 'Shared with Client', 'answer': 'later'})
    assert view(srv)['total'] == 0 and view(srv, 'closed')['points'][0]['status'] == 'Later'
    q(srv, 'UPDATE ma_points SET later_date=? WHERE company_id=?', srv.ts()[:10], CO)
    assert view(srv)['total'] == 1
    q(srv, "UPDATE candidates SET stage='Shared with Client' WHERE id=?", cid)
    assert view(srv)['total'] == 0 and view(srv, 'closed')['points'][0]['status'] == 'Out of date'
    add(srv, run_as_of=srv.ts())
    assert q(srv, 'SELECT status FROM ma_points WHERE company_id=?', CO)[0]['status'] == 'Out of date'
    assert add(srv, pt(candidate_id=cid))['results'][0]['result'] == 'already in the ATS'


def test_changed_meanwhile_is_not_overwritten(srv):
    cid = person(srv)
    n = one(srv, candidate_id=cid)['number']
    q(srv, "UPDATE candidates SET stage='Called' WHERE id=?", cid)
    r = yes(srv, n)
    assert not r['changed'] and (r['was'], r['now']) == ('Interested', 'Called') and stage(srv, cid) == 'Called'
    assert 'Changed after' in view(srv)['points'][0]['warnings'][0]
    assert yes(srv, n)['warnings'] and stage(srv, cid) == 'Called'
    assert yes(srv, n, warnings_seen=True)['changed']


@pytest.mark.parametrize('now,new,text', [('Shared with Client', 'Interested', 'backwards'), ('Placed', 'Shared with Client', 'already at Placed'), ('Not Interested', 'Shared with Client', 'is marked')])
def test_warnings(srv, now, new, text):
    cid = person(srv, stage=now)
    n = one(srv, candidate_id=cid, new_value=new)['number']
    r = yes(srv, n, new=new)
    assert text in r['warnings'][0] and stage(srv, cid) == now
    assert yes(srv, n, new=new, warnings_seen=True)['changed'] and stage(srv, cid) == new


def test_answer_must_fit_the_point(srv):
    cid = person(srv)
    n = one(srv, candidate_id=cid)['number']
    assert 'name does not fit' in yes(srv, n, name='Other Person')['error'] and 'name does not fit' in yes(srv, n, name='')['error']
    assert 'new value does not fit' in yes(srv, n, new='Placed')['error']
    c, item = cl(srv), {'number': n, 'name': 'Asha Verma', 'new_value': 'Shared with Client', 'answer': 'yes'}
    for body in ({'items': [item], 'user_words': 'yes', 'confirmed': 'true'}, {'items': [item], 'confirmed': True, 'via': 'claude'}, {'items': [item] * 2, 'user_words': 'y', 'confirmed': True},
                 {'items': [dict(item, number='MA-%d' % i) for i in range(11)], 'user_words': 'y', 'confirmed': True}):
        assert c.post('/api/ma/points/answer', json=body).status_code == 400
    assert stage(srv, cid) == 'Interested'


def test_each_answer_has_its_own_result(srv):
    a, b = person(srv), person(srv, 'Bela Shah')
    n1, n2 = one(srv, candidate_id=a)['number'], one(srv, candidate_id=b)['number']
    r = ans(srv, {'number': n1, 'name': 'Wrong', 'new_value': 'Shared with Client', 'answer': 'yes'}, {'number': n2, 'name': 'Bela Shah', 'new_value': 'Shared with Client', 'answer': 'yes'})
    assert [x['result'] for x in r] == ['refused', 'changed'] and stage(srv, a) == 'Interested' and stage(srv, b) == 'Shared with Client'


def test_who_is_meant(srv):
    a = person(srv, email='asha@example.com'); b = person(srv, mid=J2, email='asha@example.com')
    r = add(srv, pt(email='ASHA@example.com', name='Asha Verma', mandate_id=J2))['results'][0]
    assert r['saved'] and view(srv)['points'][0]['candidate_id'] == b
    q(srv, 'DELETE FROM ma_points WHERE company_id=?', CO)
    r = one(srv, email='asha@example.com', name='Asha Verma')                       # two jobs, none named
    assert {x['candidate_id'] for x in r['choose_from']} == {a, b}
    assert 'choose which record' in yes(srv, r['number'])['error']
    assert yes(srv, r['number'], candidate_id=a)['changed'] and (stage(srv, a), stage(srv, b)) == ('Shared with Client', 'Interested')
    assert add(srv, pt(email='asha@example.com', name='Asha Verma'))['results'][0]['saved'] is False
    assert add(srv, pt(name='Nobody Here'))['results'][0]['result'] == 'refused'
    assert one(srv, name='Asha', mandate_id=J2)['choose_from'][0]['candidate_id'] == b      # a first name alone is never certain
    assert not any('example.com' in json.dumps(dict(x)).replace('m1@example.com', '') for x in q(srv, 'SELECT who, text, details, choices FROM ma_points'))


def test_nothing_private_is_kept(srv):
    cid = person(srv)
    one(srv, candidate_id=cid, text='Call 98100 00000 about 24 LPA?', proof=dict(MAIL, quote='Reach a.b@example.com or +91 98100 00000, CTC 24.5 lakhs, Rs. 1,20,000 fixed. ' + 'x' * 300))
    p = q(srv, 'SELECT text, proofs FROM ma_points WHERE company_id=?', CO)[0]
    quote = json.loads(p['proofs'])[0]['quote']
    assert len(quote) <= 200 and not any(x in quote + p['text'] for x in ('98100', 'a.b@', '24', '1,20'))


def test_interview_and_undo(srv):
    cid = person(srv, stage='Shared with Client')
    kw = dict(type='interview', change='interview', new_value='2027-01-03T11:00', text='The client invites for an interview. Add it?', round_name='First round', mode='video')
    n = one(srv, candidate_id=cid, **kw)['number']
    assert any('moves the stage' in w for w in view(srv)['points'][0]['warnings'])
    assert yes(srv, n, new='2027-01-03 11:00', warnings_seen=True)['changed']
    iv = q(srv, 'SELECT * FROM interviews WHERE candidate_id=?', cid)
    assert len(iv) == 1 and iv[0]['scheduled_at'] == '2027-01-03T11:00' and iv[0]['round_name'] == 'First round' and stage(srv, cid) == 'Interview Inprocess'
    assert undo(srv, n).status_code == 200
    assert stage(srv, cid) == 'Shared with Client' and q(srv, 'SELECT status FROM interviews WHERE candidate_id=?', cid)[0]['status'] == 'cancelled'
    assert undo(srv, n).status_code == 409


def test_interview_result(srv):
    cid = person(srv, stage='Interview Inprocess')
    q(srv, "INSERT INTO interviews (candidate_id,mandate_id,owner_id,round_name,scheduled_at,status,created_at) VALUES (?,?,?,'R1','2026-12-01T10:00','scheduled','')", cid, J1, CO)
    n = one(srv, type='interview', change='interview_result', new_value='pass', candidate_id=cid)['number']
    assert yes(srv, n, new='pass')['changed']
    row = lambda: tuple(q(srv, 'SELECT status, result FROM interviews WHERE candidate_id=?', cid)[0])
    assert row() == ('completed', 'pass') and stage(srv, cid) == 'Interview Inprocess'
    assert undo(srv, n).status_code == 200 and row() == ('scheduled', '')


def test_job_status_and_joining_date(srv):
    n = one(srv, type='no_activity', change='job_status', new_value='hold', mandate_id=J1, proof={'source': 'ats'})['number']
    assert yes(srv, n, name='LV Sales Manager', new='Hold')['changed'] and q(srv, 'SELECT status FROM mandates WHERE id=?', J1)[0]['status'] == 'hold'
    assert undo(srv, n).status_code == 200 and q(srv, 'SELECT status FROM mandates WHERE id=?', J1)[0]['status'] == 'active'
    cid = person(srv, stage='Placed')
    q(srv, 'UPDATE candidates SET fee_percent=8 WHERE id=?', cid) if 'fee_percent' in q(srv, 'SELECT * FROM candidates WHERE id=?', cid)[0].keys() else None
    before = dict(q(srv, 'SELECT * FROM candidates WHERE id=?', cid)[0])
    n = one(srv, type='joining', change='joining_date', new_value='2027-03-02', candidate_id=cid)['number']
    assert yes(srv, n, new='2027-03-02')['changed']
    after = dict(q(srv, 'SELECT * FROM candidates WHERE id=?', cid)[0])
    assert {k for k in after if after[k] != before[k]} <= {'joining_date', 'updated_at'} and after['joining_date'] == '2027-03-02'
    q(srv, "UPDATE candidates SET joining_date='2027-03-09' WHERE id=?", cid)
    assert undo(srv, n).status_code == 409


def test_rejection_keeps_reason_and_undo_removes_it(srv):
    cid = person(srv, stage='Shared with Client')
    bad = add(srv, pt(candidate_id=cid, new_value='Client Rejected on Paper', reason_code='skill'))['results'][0]
    assert bad['result'] == 'refused'
    from modules.insight_capture import CODES, family_for
    code = next(iter(CODES[family_for('Client Rejected on Paper')]))
    code = code[0] if isinstance(code, (tuple, list)) else code.get('code') if isinstance(code, dict) else code
    n = one(srv, candidate_id=cid, new_value='Client Rejected on Paper', reason_code=code, client_feedback='Not enough panel experience')['number']
    assert yes(srv, n, new='Client Rejected on Paper')['changed']
    assert q(srv, 'SELECT client_feedback FROM candidate_reasons WHERE candidate_id=?', cid)[0]['client_feedback'] == 'Not enough panel experience'
    assert undo(srv, n).status_code == 200 and stage(srv, cid) == 'Shared with Client' and not q(srv, 'SELECT 1 FROM candidate_reasons WHERE candidate_id=?', cid)
    assert len(q(srv, 'SELECT 1 FROM stage_history WHERE candidate_id=?', cid)) == 2


def test_undo_limits(srv):
    cid = person(srv)
    n = one(srv, candidate_id=cid)['number']; yes(srv, n)
    pid = view(srv, 'changed')['points'][0]['id']
    assert cl(srv).post('/api/ma/points/%d/undo' % pid, json={'via': 'claude'}).status_code == 403
    assert ok(cl(srv).post('/api/candidates/%d/stage' % cid, json={'stage': 'Interview Inprocess'}))
    assert ok(cl(srv).post('/api/candidates/%d/stage' % cid, json={'stage': 'Shared with Client'}))
    assert undo(srv, n).status_code == 409                                            # moved since, even if it is back
    b = person(srv, 'Bela Shah'); n = one(srv, candidate_id=b)['number']; yes(srv, n, name='Bela Shah')
    q(srv, "UPDATE ma_points SET done_at='2026-01-01T00:00:00' WHERE candidate_id=?", b)
    assert undo(srv, n).status_code == 409


def test_point_without_change_goes_to_todo(srv):
    cid = person(srv, stage='Shared with Client')
    kw = dict(type='reminder', change='none', new_value='', candidate_id=cid, text='No feedback for 12 days. Prepare a reminder?', proof={'source': 'ats'})
    n = one(srv, **kw)['number']
    assert yes(srv, n, new='')['result'] == 'approved' and view(srv, 'todo')['total'] == 1
    assert add(srv, pt(**kw))['results'][0]['saved'] is False
    assert ans(srv, {'number': n, 'name': 'Asha Verma', 'new_value': '', 'answer': 'done'})[0]['result'] == 'done'
    assert add(srv, pt(**kw))['results'][0]['saved'] is False
    q(srv, "UPDATE ma_points SET done_at='2026-01-01T00:00:00' WHERE company_id=?", CO)
    assert add(srv, pt(**kw))['results'][0]['saved']                                   # still no feedback a week later


def test_who_may_see(srv):
    cid = person(srv); n = one(srv, candidate_id=cid)
    pid = view(srv)['points'][0]['id']
    for uid in (RIYA, FREE):
        c = cl(srv, uid)
        for r in (c.get('/api/ma/points'), c.get('/api/ma/today'), c.post('/api/ma/points', json={}), c.post('/api/ma/points/answer', json={}), c.post('/api/ma/points/%d/undo' % pid, json={})):
            assert r.status_code == 403
    assert view(srv, uid=OADMIN)['total'] == 0
    assert cl(srv, OADMIN).post('/api/ma/points/%d/undo' % pid, json={}).status_code == 404
    assert add(srv, pt(candidate_id=cid), uid=OADMIN)['results'][0]['result'] == 'refused'
    assert ok(cl(srv, OADMIN).post('/api/ma/points/answer', json={'items': [{'number': n['number'], 'name': 'Asha Verma', 'new_value': 'Shared with Client', 'answer': 'yes'}], 'user_words': 'y',
                                                                  'confirmed': True}))['results'][0]['result'] == 'refused'
    assert stage(srv, cid) == 'Interested'


def test_deleted_person_leaves_no_words(srv):
    cid = person(srv); n = one(srv, candidate_id=cid)['number']; yes(srv, n)
    q(srv, 'DELETE FROM candidates WHERE id=?', cid)
    add(srv, run_as_of=srv.ts())
    p = q(srv, 'SELECT * FROM ma_points WHERE company_id=?', CO)[0]
    assert (p['text'], p['proofs'], p['answered_words']) == ('', '[]', '') and p['status'] == 'Done'


def test_daily_read(srv):
    cid = person(srv, stage='Interested')
    t = lambda: ok(cl(srv).get('/api/ma/today'))
    d = t()
    assert d['first_run'] and d['as_of'] <= srv.ts()
    n = one(srv, candidate_id=cid)['number']
    assert t()['first_run'], 'points without run_as_of do not end the run'
    r = add(srv, pt(name='Nobody Here'), run_as_of=d['as_of'])
    assert r['note'] and t()['first_run']
    add(srv, run_as_of=d['as_of'])
    assert t()['read_from'] == d['as_of'] and not t()['first_run']
    yes(srv, n)
    w = t()['with_client'][0]
    assert (w['shared'], w['date_from']) == ('2026-12-15', 'e-mail') and w['days_waiting'] >= 0
    assert {j['mandate_id'] for j in t()['jobs']} == {J1, J2} and all('days_without_movement' in j for j in t()['jobs'])
    q(srv, "INSERT INTO interviews (candidate_id,mandate_id,owner_id,round_name,scheduled_at,status,created_at) VALUES (?,?,?,'R1','2026-12-01T10:00','scheduled','')", cid, J1, CO)
    q(srv, "INSERT INTO interviews (candidate_id,mandate_id,owner_id,round_name,scheduled_at,status,created_at) VALUES (?,?,?,'R2',?,'scheduled','')", cid, J1, CO, srv.ts()[:10] + 'T23:59')
    assert t()['interviews_without_result'][0]['round'] == 'R1' and t()['interviews_today'][0]['round'] == 'R2'


def test_daily_read_is_short_and_sorted(srv):
    from modules import ma_today
    for i in range(60):
        c = person(srv, 'Person %s Longname' % (chr(65 + i % 26) * (2 + i // 26)), stage='Shared with Client')
        if i < 40:
            add(srv, pt(candidate_id=c, new_value='Interview Inprocess' if i < 39 else 'Placed', text='A long question to the admin ' * 7, proof=dict(MAIL, quote='q ' * 100)))
    r = cl(srv).get('/api/ma/today')
    d = r.get_json()
    assert len(json.dumps(d, ensure_ascii=False, indent=2)) <= ma_today.MAX_CHARS
    assert len(d['waiting']) >= 7 and d['waiting'][0]['new_value'] == 'Placed' and d['total']['waiting'] == 40 and d['left_out']['waiting'] > 0


def test_order(srv):
    from modules import ma_points as mp
    p = lambda typ, act='none', new='': mp.order({'type': typ, 'action': act, 'new_value': new})
    assert [p('joining', 'joining_date'), p('interview', 'interview'), p('feedback'), p('stage', 'stage', 'Shared with Client'), p('missing_data')] == [0, 2, 3, 4, 5]


def test_screen_routes_behave_as_before(srv):
    cid = person(srv, stage='Called')
    c = cl(srv)
    assert c.post('/api/candidates/%d/stage' % cid, json={'stage': 'Client Rejected on Paper', 'reason_code': 'nonsense'}).status_code == 400 and stage(srv, cid) == 'Called'
    i = ok(c.post('/api/candidates/%d/interviews' % cid, json={'round_name': 'R1', 'scheduled_at': '2027-01-04T10:00', 'mode': 'video'}))['id']
    assert stage(srv, cid) == 'Interview Inprocess'
    assert ok(c.post('/api/interviews/%d/result' % i, json={'result': 'pass'}))
    assert tuple(q(srv, 'SELECT status, result FROM interviews WHERE id=?', i)[0]) == ('completed', 'pass')


def test_connector_tools(monkeypatch):
    import mcp_server as m
    t = {x['name']: x for x in m.TOOLS if x['name'].startswith('ma_')}
    assert {k: bool(v.get('write')) for k, v in t.items()} == {'ma_read_today': False, 'ma_add_points': True, 'ma_record_answers': True, 'ma_past_points': False,
                                                              'ma_read_client_limits': False, 'ma_suggest_client_limit': True,
                                                              'ma_read_joining_calls': False, 'ma_save_call_result': True, 'ma_read_money_points': False,
                                                              'ma_read_client_report': False, 'ma_read_call_note': False, 'ma_read_missing_data': False}
    sent = []
    monkeypatch.setattr(m.ats, 'post', lambda p, b: sent.append((p, b)) or {'ok': True})
    m.tool_ma_record_answers([{'number': 'MA-1'}], 'haan')
    assert sent[0][0] == '/api/ma/points/answer' and sent[0][1]['confirmed'] is False and sent[0][1]['via'] == 'claude'
    assert 'ma_record_answers' in next(x for x in m.TOOLS if x['name'] == 'move_candidate_stage')['description']
