"""Memory Agent, Wave 1B: client limits. Made-up people, clients and companies only."""

import json

import pytest

from test_ma_points import MAIL, ans, fresh, undo, view  # noqa: F401
from test_ra_pack import breakdown
from test_ra_search import ADMIN, CO, FREE, J1, OADMIN, OTHER, RIYA, card, cl, ok, srv  # noqa: F401
from test_sa_check import q

LIM = '/api/ma/limits'


@pytest.fixture(autouse=True)
def clean(srv, fresh):
    for t in ('ma_client_limits', 'ma_limit_switch', 'mandate_job_profile'):
        q(srv, 'DELETE FROM %s WHERE company_id IN (?,?)' % t, CO, OTHER)


def add(srv, value='Northwind Electric', scope='current', kind='company', client='Demo Client', **kw):
    return cl(srv).post(LIM, json=dict({'client': client, 'kind': kind, 'value': value, 'scope': scope}, **kw))


def on(srv):
    c = cl(srv)
    ok(c.post(LIM + '/compare', json={}))
    return ok(c.post(LIM + '/switch', json={'on': True}))


def lims(srv, client='Demo Client', co=CO):
    from modules import ma_limits
    c = srv.get_db()
    try:
        return ma_limits.active(c, co, client)
    finally:
        c.close()


def test_present_employee_is_marked_a_former_one_is_not(srv):
    from modules import ma_limits
    ok(add(srv)); on(srv)
    f = lambda text: ma_limits.on_card(lims(srv), text)
    now = 'Asha Rao\n6y 0m ₹ 9 Lacs Pune\nCurrent\nSales Manager at Northwind Electric India Pvt Ltd\nPrevious\nEngineer at Demo Traders'
    was = 'Asha Rao\n6y 0m ₹ 9 Lacs Pune\nCurrent\nSales Manager at Demo Traders\nPrevious\nEngineer at Northwind Electric'
    assert f(now) == {'client_limit': 'Client limit: works at Northwind Electric now'}
    assert f(was) == {'limit_fine': 'Northwind Electric'}
    assert f('Asha Rao\nCurrent: Sales of Northwind Electric at Demo Traders') == {}
    assert f('Asha Rao\nCurrent: Sales Manager at Demo Traders\nKey skills: Northwind Electric switchgear') == {}
    assert f('Asha Rao\nPrevious: Sales Manager at Northwind Electric') == {'limit_fine': 'Northwind Electric'}
    assert f('Asha Rao\nKey skills: Northwind Electric, sales') == {'limit_check': 'Northwind Electric'}
    assert f('Asha Rao\nCurrent: Sales Manager at Northwind Foods') == {}


def test_current_and_former(srv):
    from modules import ma_limits
    ok(add(srv, scope='current_and_former')); on(srv)
    f = lambda text: ma_limits.on_card(lims(srv), text)
    assert f('A\nCurrent: Manager at Demo Traders\nPrevious: Engineer at Northwind Electric') == {'client_limit': 'Client limit: worked at Northwind Electric earlier'}
    assert f('A\nPrevious: Engineer at Northwind Electric')['client_limit']
    assert f('A\nCurrent: Manager at Demo Traders\nKey skills: Northwind Electric') == {'limit_check': 'Northwind Electric'}


def test_off_until_the_effect_was_seen(srv):
    c = cl(srv)
    assert c.post(LIM + '/compare', json={}).status_code == 400
    ok(add(srv))
    assert lims(srv) == [] and c.post(LIM + '/switch', json={'on': True}).status_code == 409
    rows = ok(c.post(LIM + '/compare', json={}))['comparison']
    assert [(r['before'][0], r['after'][0]) for r in rows] == [('open', 'skip'), ('open', 'open'), ('open', 'open'), ('open', 'open')]
    assert rows[1]['before'] == rows[1]['after'] and rows[2]['before'] == rows[2]['after'] and 'check client limit' in rows[3]['why']
    assert c.post(LIM + '/switch', json={'on': True, 'via': 'claude'}).status_code == 403
    assert ok(c.post(LIM + '/switch', json={'on': True}))['on'] and lims(srv)
    ok(add(srv, value='Contoso Panels'))                                   # a new limit: look again before the next switch-on
    assert not ok(c.get(LIM))['compared'] and lims(srv)
    assert not ok(c.post(LIM + '/switch', json={'on': False}))['on'] and lims(srv) == []


def test_screening(srv, monkeypatch):
    from modules import naukri_screen as ns
    breakdown(srv, target=['Northwind Electric'])
    seen = []

    def fake(core, key, system, chunks, facts):
        seen.append(facts)
        return [({'results': [{'key': c['key'], 'role_fit': 4, 'domain_fit': 4, 'core_fit': 3, 'reason': 'fits', 'flags': []} for c in ch]}, None) for ch in chunks]
    monkeypatch.setattr(ns, '_screen_chunks', fake)
    monkeypatch.setattr(ns, '_deepseek_key', lambda core: 'k')
    texts = [card('Asha Rao', 'Northwind Electric'), 'Bela Shah\n6y 0m  ₹ 9 Lacs  Pune\nCurrent: Sales Manager at Demo Traders\nPrevious: Engineer at Northwind Electric\nKey skills: MCB']

    def run():
        r = cl(srv).post('/api/extension/screen', json={'mandate_id': J1, 'profiles': [{'key': str(i), 'text': t} for i, t in enumerate(texts)]})
        assert r.status_code == 200, r.get_json()
        return {x['key']: x for x in r.get_json()['results']}
    before = run()
    ok(add(srv)); still = run()
    assert before['0']['verdict'] == 'open' and [still[k]['score'] for k in '01'] == [before[k]['score'] for k in '01'] and 'client_limit' not in seen[-1]['0']
    on(srv); after = run()
    assert after['0']['verdict'] == 'skip' and after['0']['reason'].startswith('Client limit: works at Northwind Electric now') and 'target co.' not in after['0']['flags']
    assert after['1']['verdict'] == before['1']['verdict'] and after['1']['score'] == before['1']['score']
    from modules.card_facts import facts_line
    assert 'NOT ALLOWED' in facts_line(seen[-1]['0']) and 'EARLIER, not now: the client allows this' in facts_line(seen[-1]['1'])


def test_screening_works_when_limits_fail(srv, monkeypatch):
    from modules import ma_limits
    ok(add(srv)); on(srv)
    monkeypatch.setattr(ma_limits, 'for_client', lambda *a: 1 / 0)
    c = srv.get_db()
    assert ma_limits.active(c, CO, 'Demo Client') == [] and ma_limits.lines(c, CO, 'Demo Client') == []
    c.close()


def test_matching(srv):
    from modules import match_rank as mr
    m = {'role': 'Sales Manager', 'client': 'Demo Client'}
    c = {'designation': 'Sales Manager', 'company': 'Northwind Electric India', 'experience': 6}
    spec = mr.job_spec(m, {'companies': {'target': ['Northwind Electric']}, 'titles': ['Sales Manager']})
    plain = mr.score(c, spec, None, 0, 1)
    assert not plain['out_of_range'] and mr.score(c, dict(spec, client_limits=[]), None, 0, 1) == plain
    ok(add(srv)); on(srv)
    spec['client_limits'] = lims(srv)
    x = mr.score(c, spec, None, 0, 1)
    assert x['out_of_range'] and x['why_out'][0].startswith('Client limit') and 'target co.' not in x['flags']
    y = mr.score(dict(c, company='Demo Traders'), spec, None, 0, 1, 'Previous: Engineer at Northwind Electric')
    assert not y['out_of_range']


def test_other_names_of_the_client(srv):
    ok(add(srv)); ok(add(srv, value='Demo Client Automation Group', kind='name')); on(srv)
    want = {'Northwind Electric', 'Demo Client Automation Group'}
    assert {x['name'] for x in lims(srv)} == want == {x['name'] for x in lims(srv, 'Demo Client Automation Group Ltd')}
    assert lims(srv, 'Another Client') == [] and lims(srv, '') == []
    from modules import ma_limits
    assert ma_limits.on_profile(lims(srv), 'Demo Client Automation Group')['client_limit'] == 'Client limit: works at the client (Demo Client Automation Group) now'


def test_suggested_limit_waits_for_a_yes(srv):
    r = ok(add(srv, via='claude', text='The client does not take present Northwind people. Save it?', proof=MAIL))
    assert r['saved'] and not ok(cl(srv).get(LIM))['limits']
    assert not ok(add(srv, via='claude', proof=MAIL))['saved']
    p = view(srv)['points'][0]
    assert (p['name'], p['now'], p['new_value']) == ('Demo Client', 'no limit saved', 'Northwind Electric: current employees only')
    item = {'number': r['number'], 'name': 'Demo Client', 'new_value': p['new_value'], 'answer': 'yes'}
    assert ans(srv, dict(item, new_value='Northwind Electric: current and former employees'))[0]['result'] == 'refused'
    assert ans(srv, item)[0]['changed']
    l = ok(cl(srv).get(LIM))['limits'][0]
    assert l['proof']['date'] == '2026-12-15' and l['approved_via'] == 'claude' and l['scope'] == 'current'
    # a correction replaces it, and Undo brings the old one back
    r2 = ok(add(srv, scope='current_and_former', via='claude', proof=dict(MAIL, message_id='<m9@example.com>', date='2026-12-20')))
    assert ans(srv, dict(item, number=r2['number'], new_value='Northwind Electric: current and former employees'))[0]['was'] == 'Northwind Electric: current employees only'
    scopes = lambda: [x['scope'] for x in ok(cl(srv).get(LIM))['limits']]
    assert scopes() == ['current_and_former']
    assert undo(srv, r2['number']).status_code == 200 and scopes() == ['current']
    ok(cl(srv).post(LIM + '/%d/remove' % ok(cl(srv).get(LIM))['limits'][0]['id'], json={}))
    assert undo(srv, r['number']).status_code == 409 and scopes() == []


def test_wrong_input(srv):
    assert 'The clients are: Demo Client' in add(srv, client='Nobody').get_json()['error']
    assert add(srv, scope='').status_code == 400 and add(srv, value='').status_code == 400 and add(srv, kind='name', value='Demo Client Ltd').status_code == 400
    for t in ('Female only', 'No one above 40 years old', 'Only married men'):
        assert add(srv, kind='text', value=t).status_code == 400
    ok(add(srv, kind='text', value='Nobody with a notice period above 60 days'))
    assert add(srv, kind='text', value='Nobody with a notice period above 60 days').status_code == 409
    r = ok(cl(srv).post('/api/ma/points', json={'points': [{'type': 'client_limit', 'change': 'client_limit', 'text': 'Save a limit?', 'proof': MAIL}]}))
    assert r['results'][0]['result'] == 'refused'


def test_shown_in_breakdown_pack_and_rule_book(srv):
    breakdown(srv, target=['Northwind Electric India', 'Demo Traders'])
    u = '/api/job-profile/%d' % J1
    assert ok(cl(srv).get(u))['limit_warnings'] == []
    ok(add(srv))
    w = ok(cl(srv).get(u))
    assert len(w['limit_warnings']) == 1 and 'Former employees are fine' in w['limit_warnings'][0] and w['profile']['companies']['target'] == ['Northwind Electric India', 'Demo Traders']
    assert ok(cl(srv, RIYA).get(u))['limit_warnings'] == []
    for p in ('pack', 'rules'):
        assert ok(cl(srv).get('/api/ra/mandate/%d/%s' % (J1, p)))['client_limits'] == ['Northwind Electric: current employees only']


def test_ra_cannot_suggest_a_limited_person(srv):
    from test_ma_points import J2, person
    a, b = person(srv, company='Northwind Electric', mid=J2), person(srv, 'Bela Shah', company='Demo Traders', mid=J2)
    ok(add(srv)); on(srv)
    s = lambda cid: cl(srv).post('/api/ra/mandate/%d/suggestions' % J1, json={'candidate_id': cid, 'reason': 'Sells switchgear to panel builders'})
    assert s(a).status_code == 409 and 'Client limit' in s(a).get_json()['error'] and s(b).status_code == 200


def test_who_may_see(srv):
    ok(add(srv)); i = ok(cl(srv).get(LIM))['limits'][0]['id']
    for uid in (RIYA, FREE):
        c = cl(srv, uid)
        assert {r.status_code for r in (c.get(LIM), c.post(LIM, json={}), c.post(LIM + '/compare', json={}), c.post(LIM + '/switch', json={}), c.post(LIM + '/%d/remove' % i, json={}))} == {403}
    assert ok(cl(srv, OADMIN).get(LIM))['limits'] == [] and cl(srv, OADMIN).post(LIM + '/%d/remove' % i, json={}).status_code == 404
    assert cl(srv).post(LIM + '/%d/remove' % i, json={'via': 'claude'}).status_code == 403
    on(srv)
    assert lims(srv) and lims(srv, co=OTHER) == []


def test_sa_check_calls_it_avoid_not_target(srv):
    from test_sa_check import lst, screen
    breakdown(srv, target=['Northwind Electric'])
    gid = screen(srv, [(card('Asha Rao', 'Northwind Electric'), 'skip', 20), (card('Bela Shah', 'Northwind Electric'), 'open', 80)])
    why = lambda: json.dumps(lst(srv, gid)['people'] if 'people' in lst(srv, gid) else lst(srv, gid))
    before = why()
    ok(add(srv)); on(srv)
    assert 'avoid' not in before and 'avoid company' in why()
