"""
Naukri Talent Map (modules/sa_map.py). Made-up people only; the AI is a fake.
Run:   pytest test_sa_map.py -q
"""
import json

import pytest

import test_sa_check as T
from test_ra_search import ADMIN, CO, FREE, J1, J2, OADMIN, RIYA, card, cl, ok, ready, srv  # noqa: F401 (srv is a fixture)
from test_sa_check import q, screen

MAP = '/api/sa/map'


@pytest.fixture(autouse=True)
def fresh(srv):
    (T.fresh.__wrapped__ if hasattr(T.fresh, '__wrapped__') else T.fresh.__pytest_wrapped__.obj)(srv)
    for t in ('sa_tags', 'sa_tag_runs', 'sa_tag_log', 'sa_settings'):
        q(srv, 'DELETE FROM ' + t)
    q(srv, "UPDATE mandates SET role='LV Sales Manager' WHERE id IN (?,?)", J1, J2)


def c(name, title, skills, company='Demo Co', city='Pune', exp='6y 0m'):
    return '%s\n%s  ₹ 9 Lacs  %s\nCurrent: %s at %s\nPrevious: Engineer at Old Demo\nKey skills: %s\n' % (name, exp, city, title, company, skills)


def rows(*cards):
    return [(x, 'skip', 20) for x in cards]


def get(srv, uid=ADMIN, **a):
    return ok(cl(srv, uid).get(MAP, query_string=a))


def names(d):
    return sorted(x['name'] for x in d['people'])


def one(srv, name):
    r = q(srv, 'SELECT t.* FROM sa_tags t JOIN ra_people p ON p.id=t.person_id WHERE p.name=?', name)
    return dict(r[0])


PAGE = (c('Asha Rao', 'Sales Manager', 'MCB, MCCB'), c('Bharat Nair', 'Business Development Manager', 'LV panels, ACB', city='Bangalore'), c('Chitra Joshi', 'Production Engineer', 'MCCB assembly'),
        c('Dev Pillai', 'Area Sales Manager', 'LT cables, dealers', 'Cable Demo Ltd'), c('Esha Das', 'Deputy Manager', 'MCB'), c('Farid Shah', 'Quality Manager', 'LV panels'),
        c('Gita Verma', 'Marketing Manager', 'campaigns, events', 'Cable Demo India', 'Mumbai'))


def test_who_enters_the_map(srv):
    screen(srv, rows(*PAGE))
    d = get(srv)
    assert names(d) == ['Asha Rao', 'Bharat Nair', 'Dev Pillai', 'Gita Verma']                     # every product, no production, quality or unclear title
    assert d['counts'] == {'everyone': 7, 'in_map': 4, 'check_tag': 0, 'not_clear': 1} and d['screenings_left_to_tag'] == 0
    assert names(get(srv, function='bd', product='lv')) == ['Bharat Nair'] == names(get(srv, q='business development LV Bengaluru'))
    assert names(get(srv, function='sales', product='cables')) == ['Dev Pillai'] and names(get(srv, function='marketing', product='cables')) == ['Gita Verma']      # her card names the product only in the company
    assert names(get(srv, show='unclear')) == ['Esha Das']
    assert d['by_company'][0]['people'] == 2 and {x['name']: x['people'] for x in d['by_city']}['Pune'] == 2      # "Cable Demo Ltd" = "Cable Demo India"
    assert names(get(srv, company='Cable Demo Pvt Ltd')) == ['Dev Pillai', 'Gita Verma'] and names(get(srv, city='Bengaluru')) == ['Bharat Nair']


def test_filters(srv):
    screen(srv, rows(c('Asha Rao', 'Sales Manager', 'MCB', exp='4y 0m'), c('Bharat Silva', 'Sales Manager', 'cables', exp='12y 0m')))
    assert names(get(srv, exp_min=5)) == ['Bharat Silva'] and names(get(srv, exp_max=5)) == ['Asha Rao']
    assert names(get(srv, q='lv')) == ['Asha Rao']                                              # not "Silva"
    q(srv, "UPDATE ra_people SET last_seen='2026-11-10T10:00:00'")
    assert get(srv, seen_since='2026-11-11')['total'] == 0 and get(srv, seen_since='2026-11-10')['total'] == 2
    for a in ({'function': 'boss'}, {'product': 'cars'}, {'exp_min': 'x'}, {'seen_since': 'May'}, {'show': 'all'}):
        assert cl(srv).get(MAP, query_string=a).status_code == 400
    assert get(srv, q="100%_' OR 1=1")['total'] == 0


def test_an_earlier_employer_is_not_the_product(srv):
    screen(srv, rows(c('Asha Rao', 'Sales Manager', 'dealers').replace('Old Demo', 'Old Solar Cables'), c('Bharat Nair', 'Sales Manager', 'dealers').replace('Previous: Engineer at Old Demo', 'Previous\nEngineer at Old Solar Cables')))
    assert names(get(srv, product='none')) == ['Asha Rao', 'Bharat Nair']


def test_a_later_matching_job_brings_the_person_in(srv):
    q(srv, "UPDATE mandates SET role='Production Head' WHERE id=?", J2)
    screen(srv, rows(PAGE[2], PAGE[5]))
    assert get(srv)['total'] == 0
    screen(srv, rows(PAGE[2], PAGE[5]), mid=J2, day='2026-11-20')
    assert names(get(srv)) == ['Chitra Joshi', 'Farid Shah'] and get(srv)['counts']['everyone'] == 2


def test_a_job_without_a_clear_function_is_named(srv):
    q(srv, "UPDATE mandates SET role='Zonal Lead' WHERE id=?", J2)
    screen(srv, rows(PAGE[0]), mid=J2)
    d = get(srv)
    assert d['total'] == 0 and d['jobs_without_function'] == ['Zonal Lead']


def ai_cards(srv, cards, tags, mid=J1):
    """A screening whose AI answers also have tags."""
    from modules import screen_runs
    with srv.app.test_request_context():
        from flask import session
        session['user_id'] = ADMIN
        conn, info = srv.get_db(), {}
        try:
            screen_runs.save_run(conn, {'id': mid}, [{'key': str(i), 'name': t.split('\n')[0]} for i, t in enumerate(cards)], [{'key': str(i), 'text': t} for i, t in enumerate(cards)],
                                 [dict({'key': str(i), 'verdict': 'open', 'score': 70}, **({'tags': tags[i]} if tags[i] else {})) for i in range(len(cards))], 'P', [], {}, 0, info)
        finally:
            conn.close()
    return info['run_id']


def test_title_and_ai_are_compared(srv):
    t = lambda f, *p: {'function': f, 'products': list(p)}
    ai_cards(srv, PAGE[:5], [t('sales', 'lv'), t('sales', 'lv'), t('nonsense', 'x'), t('sales', 'solar'), t('sales', 'lv')])
    assert (one(srv, 'Asha Rao')['needs_check'], one(srv, 'Chitra Joshi')['ai_function'], one(srv, 'Chitra Joshi')['needs_check']) == (0, '', 0)
    b, e = one(srv, 'Bharat Nair'), one(srv, 'Esha Das')
    assert (b['function'], b['function_from'], b['needs_check']) == ('bd', 'title', 1)              # the title wins until the admin decides
    assert (e['function'], e['function_from'], e['in_map']) == ('sales', 'ai', 1)
    d = get(srv, show='check')
    assert names(d) == ['Bharat Nair', 'Dev Pillai']
    assert {x['name']: x['tag']['ai_says'] for x in d['people']}['Bharat Nair']['function'] == 'Sales'
    ai_cards(srv, PAGE[1:2], [None])                                                                 # a later answer without tags forgets nothing
    assert one(srv, 'Bharat Nair')['needs_check'] == 1


def test_a_correction_is_kept_and_logged(srv):
    screen(srv, rows(*PAGE))
    pid = one(srv, 'Esha Das')['person_id']
    r = ok(cl(srv).post('%s/%d/tag' % (MAP, pid), json={'function': 'sales', 'products': ['lv', 'cables']}))['tag']
    assert r['in_map'] and r['function_from'] == 'admin' and names(get(srv, function='sales', product='cables')) == ['Dev Pillai', 'Esha Das']
    ai_cards(srv, [PAGE[4]], [{'function': 'quality', 'products': ['ev']}])
    x = one(srv, 'Esha Das')
    assert (x['function'], x['products'], x['needs_check']) == ('sales', ',lv,cables,', 0)
    h = ok(cl(srv).get('%s/%d/history' % (MAP, pid)))['history']
    assert h[0]['old'] == ['not clear', 'LV switchgear and panels'] and h[0]['new'][0] == 'Sales' and h[0]['by'] == 'ra_admin'
    ok(cl(srv).post('%s/%d/tag' % (MAP, pid), json={'function': 'production'}))
    assert 'Esha Das' not in names(get(srv))
    for bad in ({'function': 'boss'}, {'function': ''}, {'products': 'lv'}, {'products': ['lv', 'x']}):
        assert cl(srv).post('%s/%d/tag' % (MAP, pid), json=bad).status_code == 400


def test_claude_only_suggests(srv):
    screen(srv, rows(PAGE[4]))
    pid = one(srv, 'Esha Das')['person_id']; u = '%s/%d' % (MAP, pid)
    assert cl(srv).post(u + '/tag', json={'function': 'sales', 'via': 'claude'}).status_code == 403
    s = ok(cl(srv).post(u + '/suggest', json={'function': 'sales', 'reason': 'Card says channel sales of MCB', 'via': 'claude'}))
    assert one(srv, 'Esha Das')['function'] == '' and len(get(srv)['waiting']) == 1
    assert cl(srv).post(u + '/suggest', json={'function': 'bd', 'reason': 'Another reason'}).status_code == 409
    y = '%s/suggestions/%d/yes' % (MAP, s['suggestion_id'])
    assert cl(srv).post(y, json={'via': 'claude'}).status_code == 403
    assert ok(cl(srv).post(y, json={}))['tag']['function'] == 'sales' and cl(srv).post(y, json={}).status_code == 409
    assert get(srv)['waiting'] == []
    for bad in ({'function': 'sales', 'reason': 'Same tags again'}, {'function': 'bd', 'reason': 'x'}, {'function': 'bd', 'reason': 'young female'}):
        assert cl(srv).post(u + '/suggest', json=bad).status_code == 400


def test_in_the_ats_and_which_searches(srv):
    s = ready(srv)
    screen(srv, rows(*PAGE[:2]), sid=s['id'])
    screen(srv, rows(PAGE[0]), mid=J2, day='2026-11-20')
    T.add(srv, 'Asha Rao', 'Demo Co')
    p = {x['name']: x for x in get(srv)['people']}
    assert p['Asha Rao']['in_ats']['stage'] == 'Screening' and p['Asha Rao']['cv'] == 'In the ATS'
    assert p['Bharat Nair']['cv'] == 'Seen on Naukri, CV not opened' and p['Bharat Nair']['in_ats'] is None
    assert p['Asha Rao']['searches'] == ['String not recorded, LV Sales Manager (Demo Client)', 'LVS-001, LV Sales Manager (Demo Client)']


def test_saved_cards_are_tagged_later_without_ai(srv, monkeypatch):
    from modules import sa_map
    monkeypatch.setattr(sa_map, 'tag_run', lambda *a: 1 / 0)
    screen(srv, rows(*PAGE))                                                                         # tagging failed: the screening is saved all the same
    assert q(srv, 'SELECT COUNT(*) FROM ra_sightings')[0][0] == 7 and get(srv)['screenings_left_to_tag'] == 1
    monkeypatch.undo()
    monkeypatch.setattr(srv, 'call_deepseek', lambda *a, **k: 1 / 0)
    assert sa_map.load_some() >= 1 and sa_map.load_some() == 0
    assert get(srv)['total'] == 4


def test_an_older_page_loaded_later_does_not_change_the_tags(srv):
    from modules import sa_map
    screen(srv, rows(c('Asha Rao', 'Sales Manager', 'MCB'))); screen(srv, rows(c('Asha Rao', 'Marketing Manager', 'cables')), day='2026-11-20')
    old = q(srv, 'SELECT MIN(run_id) FROM ra_sightings')[0][0]
    conn = srv.get_db(); sa_map.tag_run(conn, old); conn.close()
    assert (one(srv, 'Asha Rao')['function'], one(srv, 'Asha Rao')['products']) == ('marketing', ',cables,')


def fake_ai(calls, tags=True):
    def f(key, payload, timeout=60, endpoint=''):
        s, u = payload['messages'][0]['content'], payload['messages'][1]['content']
        calls.append((s, payload['max_tokens']))
        import re
        out = [dict({'key': k, 'role_fit': 3, 'domain_fit': 3, 'core_fit': 2, 'rule_break': '', 'reason': 'ok', 'flags': []},
                    **({'tag_function': 'sales', 'tag_products': ['lv']} if tags and 'TAGS FOR THE TALENT MAP' in s else {})) for k in re.findall(r'\[key: (.+?)\]', u)]

        class R:
            status_code = 200; text = ''
            def raise_for_status(self): pass
            def json(self): return {'choices': [{'message': {'content': json.dumps({'results': out})}}]}
        return R()
    return f


@pytest.fixture
def ai(srv, monkeypatch):
    calls, real = [], srv.get_setting
    monkeypatch.setattr(srv, 'get_setting', lambda k, default='': 'k' if k == 'deepseek_api_key' else real(k, default))
    monkeypatch.setattr(srv, 'call_deepseek', fake_ai(calls))
    from modules import job_profile, naukri_screen
    monkeypatch.setattr(job_profile, 'ensure', lambda *a, **k: {'profile': {}})
    naukri_screen._rl.clear()
    return calls


def shot(srv):
    return ok(cl(srv).post('/api/extension/screen', json={'mandate_id': J1, 'profiles': [{'key': 'a', 'name': 'Esha Das', 'text': PAGE[4]}]}))['results'][0]


def test_ai_tags_are_off_until_compared_and_do_not_change_the_score(srv, ai):
    a = shot(srv)
    assert 'TALENT MAP' not in ai[-1][0] and one(srv, 'Esha Das')['function'] == ''
    assert cl(srv).post(MAP + '/ai', json={'on': True}).status_code == 400
    d = ok(cl(srv).post(MAP + '/ai/compare', json={}))['last_comparison']
    assert d['cards'] == 20 and d['with_tags'] == {'verdicts': 0, 'biggest_score_change': 0} and 5 < d['functions_right'] < 20
    assert ok(cl(srv).post(MAP + '/ai', json={'on': True}))['on'] is True
    before = ai[0]
    b = shot(srv)
    assert ai[-1][0].startswith(before[0]) and ai[-1][1] == before[1] + 30                          # the old instructions, word for word, plus the tags
    assert (a['verdict'], a['score']) == (b['verdict'], b['score']) and one(srv, 'Esha Das')['function'] == 'sales'
    assert cl(srv).post(MAP + '/ai', json={'on': False, 'via': 'claude'}).status_code == 403
    ok(cl(srv).post(MAP + '/ai', json={'on': False})); shot(srv)
    assert ai[-1][0] == before[0]


def test_screening_works_when_the_ai_gives_no_tags_or_the_map_is_broken(srv, ai, monkeypatch):
    conn = srv.get_db(); conn.execute("INSERT INTO sa_settings (company_id, key, value) VALUES (?,'ai_tags','1')", (CO,)); conn.commit(); conn.close()
    monkeypatch.setattr(srv, 'call_deepseek', fake_ai([], tags=False))
    assert shot(srv)['verdict'] in ('open', 'maybe', 'skip')
    q(srv, 'ALTER TABLE sa_tags RENAME TO sa_tags_x'); q(srv, 'ALTER TABLE sa_settings RENAME TO sa_settings_x')
    try:
        assert shot(srv)['verdict'] in ('open', 'maybe', 'skip')
    finally:
        q(srv, 'ALTER TABLE sa_tags_x RENAME TO sa_tags'); q(srv, 'ALTER TABLE sa_settings_x RENAME TO sa_settings')


def test_who_can_use_it(srv):
    screen(srv, rows(PAGE[0]))
    pid = one(srv, 'Asha Rao')['person_id']
    s = ok(cl(srv).post('%s/%d/suggest' % (MAP, pid), json={'function': 'bd', 'reason': 'Card shows new business'}))['suggestion_id']
    gets, posts = [MAP, MAP + '/ai', '%s/%d/history' % (MAP, pid)], [MAP + '/ai', MAP + '/ai/compare', '%s/%d/tag' % (MAP, pid), '%s/%d/suggest' % (MAP, pid), '%s/suggestions/%d/yes' % (MAP, s)]
    for uid in (RIYA, FREE):
        assert {cl(srv, uid).get(p).status_code for p in gets} == {403} == {cl(srv, uid).post(p, json={}).status_code for p in posts}
    o = cl(srv, OADMIN)
    assert get(srv, OADMIN)['counts']['everyone'] == 0 and o.get(gets[2]).status_code in (403, 404)
    assert {o.post(p, json={'function': 'bd', 'reason': 'Reason here'}).status_code for p in posts[2:]} <= {403, 404}
    assert one(srv, 'Asha Rao')['function'] == 'sales'


def test_answers_stay_small_and_without_contacts(srv):
    many = [c(n, 'Sales Manager', 'MCB, ' + 'long skill name, ' * 30 + '98' + '76543210 a@example.com') for n in T.names(60)]
    screen(srv, rows(*many))
    d = get(srv, brief=1); t = json.dumps(d, ensure_ascii=False, indent=2)
    assert len(d['people']) == 25 and d['next_offset'] == 25 and len(t) < 40000 and '76543210' not in t and 'example.com' not in t
    seen, off = [], 0
    while off is not None:
        d = get(srv, brief=1, offset=off); seen += names(d); off = d['next_offset']
    assert len(set(seen)) == 60


REAL = ('%s\n11y 0m\n₹ 11 Lacs\nVerified phone & email\nPune\nCurrent\n%s at Demo Switchgear\nPrevious\nEngineer at Old Demo\nEducation\nB.Tech\nPref. locations\nPune, \nMumbai \n+5 more\n'
        'Key skills\n%s\nMay also know\nCCNA\n|\nNetwork Ad...\nmore\ncandidate default profile\nHeadline | with a bar\nView phone number\nCall candidate\nVerified phone & email\n1,100 similar profiles\nComment\n|\nSave\n12\n3\nCV')


def real(name, title, *skills):
    return REAL % (name, title, ' |\n'.join(skills))


def test_every_skill_and_city_of_a_real_card_is_read():
    from modules.screen_page import card_fields
    f = card_fields(real('Asha Rao', 'Manager', 'Area Sales Management', 'Key Account Management', 'MCCB'))
    assert f['key_skills'] == ['Area Sales Management', 'Key Account Management', 'MCCB'] and f['preferred_locations'] == ['Pune', 'Mumbai'] and f['location'] == 'Pune'
    f = card_fields('Asha Rao\n6y 0m\n₹ 9 Lacs\nPune\nCurrent\nManager at Demo\nKey skills\nACB\nMCB\nSenior manager with eleven years of selling experience in LV switchgear\nVerified phone & email\nComment\nPune')
    assert f['key_skills'] == ['ACB', 'MCB']
    f = card_fields('Asha Rao\n6y 0m  ₹ 9 Lacs  Pune\nCurrent: Manager at Demo\nKey skills: ACB, MCB\nPref. Location: Noida, Delhi\nsome text')
    assert f['key_skills'] == ['ACB', 'MCB'] and f['preferred_locations'] == ['Noida', 'Delhi']


@pytest.mark.parametrize('title,fn', [('Bids Manager', 'presales'), ('Senior Offer Manager', 'product'), ('Deputy General Manager Strategic Mark...', 'marketing'), ('Manager Area Sale\u2026', 'sales'),
                                      ('Assistant Manager - Pro...', ''), ('Manager', ''), ('Senior Engineer', ''), ('Production Manager', 'production')])
def test_titles(title, fn):
    from modules.sa_map import title_function
    assert title_function(title) == fn


def test_a_guess_from_skills_is_marked_and_only_for_unclear_titles(srv):
    screen(srv, rows(real('Asha Rao', 'Manager', 'Area Sales Management', 'Key Account Management', 'MCCB'), real('Bharat Nair', 'Manager', 'Marketing', 'Sales', 'Excel'),
                     real('Chitra Joshi', 'Production Manager', 'Sales', 'Channel Sales'), real('Dev Pillai', 'Manager', 'Project Management', 'Project Planning')))
    a = one(srv, 'Asha Rao')
    assert (a['function'], a['function_from'], a['needs_check'], a['in_map'], a['products']) == ('sales', 'skills', 1, 1, ',lv,')
    assert [one(srv, n)['function'] for n in ('Bharat Nair', 'Chitra Joshi', 'Dev Pillai')] == ['', 'production', '']
    x = get(srv, show='check')['people']
    assert [p['name'] for p in x] == ['Asha Rao'] and x[0]['tag']['guess'] and x[0]['tag']['ai_says'] is None
    ok(cl(srv).post('%s/%d/tag' % (MAP, a['person_id']), json={'function': 'sales'}))
    assert one(srv, 'Asha Rao')['needs_check'] == 0


def test_saved_people_are_read_again(srv):
    from modules import sa_map
    screen(srv, rows(real('Asha Rao', 'Manager', 'Area Sales Management', 'Key Account Management', 'MCCB'), real('Bharat Nair', 'Manager', 'Sales', 'Channel Sales')))
    b = one(srv, 'Bharat Nair')['person_id']
    ok(cl(srv).post('%s/%d/tag' % (MAP, b), json={'function': 'quality', 'products': []}))
    q(srv, "UPDATE ra_people SET key_skills='Area Sales Management', location='Verified phone & email'"); q(srv, 'UPDATE sa_tag_runs SET rev=1')
    assert sa_map.load_some() == 1
    p = {r['name']: r for r in q(srv, 'SELECT * FROM ra_people')}
    assert p['Asha Rao']['location'] == 'Pune' and p['Asha Rao']['key_skills'].endswith('MCCB') and one(srv, 'Asha Rao')['city'] == 'pune'
    assert one(srv, 'Bharat Nair')['function'] == 'quality'                                          # the admin's tag stays


def test_the_check_list_shows_the_tag(srv):
    d = T.lst(srv, screen(srv, rows(*PAGE[:3])))
    x = {p['name']: p for p in d['cards']}
    assert x['Bharat Nair']['tag'] == 'Business development; LV switchgear and panels; in the talent map' and x['Chitra Joshi']['tag'].endswith('not in the talent map')
    assert x['Asha Rao']['person_id'] == one(srv, 'Asha Rao')['person_id']


def test_connector_tools(monkeypatch):
    import mcp_server as m
    from modules import match_text, sa_map
    assert m._MAP_FUNCTIONS == list(match_text.FUNCTIONS) and m._MAP_PRODUCTS == list(sa_map.PRODUCTS)
    sent = []
    monkeypatch.setattr(m.ats, 'get', lambda p, params=None: sent.append((p, params)) or {'ok': True})
    monkeypatch.setattr(m.ats, 'post', lambda p, b: sent.append((p, b)) or {'ok': True})
    m.tool_sa_search_map(function='bd', text='LV Pune')
    m.tool_sa_suggest_tag(5, 'Card says sales', products=[])
    assert sent == [('/api/sa/map', {'function': 'bd', 'q': 'LV Pune', 'show': 'map', 'brief': 1}), ('/api/sa/map/5/suggest', {'reason': 'Card says sales', 'products': [], 'via': 'claude'})]
