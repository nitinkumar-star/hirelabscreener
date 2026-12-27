"""
Naukri Talent Map, what the admin controls (modules/sa_map_admin.py). Made-up people only; the AI is a fake.
Run:   pytest test_sa_map_admin.py -q
"""
import json
import re

import pytest

import test_sa_check as T
import test_sa_map as M
from test_ra_search import ADMIN, CO, FREE, J1, J2, OADMIN, OTHER, RIYA, cl, ok, srv  # noqa: F401 (srv is a fixture)
from test_sa_check import q, screen
from test_sa_map import MAP, c, get, names, one, real, rows

unwrap = lambda f: getattr(f, '__wrapped__', None) or f.__pytest_wrapped__.obj


@pytest.fixture(autouse=True)
def fresh(srv):
    unwrap(M.fresh)(srv)
    for t in ('sa_deleted', 'sa_ai_asked', 'ext_screen_prompts', 'screen_feedback'):
        q(srv, 'DELETE FROM ' + t)
    q(srv, "DELETE FROM api_usage WHERE endpoint='sa-tag-unclear'")


def post(srv, path, uid=ADMIN, **d):
    return cl(srv, uid).post(MAP + path, json=d)


# ── nearby list ──────────────────────────────────────────────────────────
def test_nearby_list_effect_save_and_original(srv):
    from modules import match_text as mt
    screen(srv, rows(*M.PAGE))
    before = json.dumps(mt.NEARBY)
    assert get(srv)['nearby']['original'] and names(get(srv)) == ['Asha Rao', 'Bharat Nair', 'Dev Pillai', 'Gita Verma']
    r = ok(post(srv, '/nearby', function='sales', nearby=['bd', 'production', 'quality']))
    assert (r['join'], r['leave'], r['saved']) == (2, 1, False) and get(srv)['nearby']['original'] and get(srv)['total'] == 4      # only looked
    assert ok(post(srv, '/nearby', function='sales', nearby=['bd', 'production', 'quality'], save=True))['saved']
    d = get(srv)
    assert names(d) == ['Asha Rao', 'Bharat Nair', 'Chitra Joshi', 'Dev Pillai', 'Farid Shah'] and not d['nearby']['original'] and d['nearby']['list']['production'] == ['quality']
    screen(srv, rows(c('Hari Iyer', 'Production Manager', 'MCB'), c('Indu Rao', 'Marketing Manager', 'MCB')), day='2026-11-20')                        # later screenings follow it
    assert (one(srv, 'Hari Iyer')['in_map'], one(srv, 'Indu Rao')['in_map']) == (1, 0)
    ok(post(srv, '/%d/tag' % one(srv, 'Esha Das')['person_id'], function='quality'))
    assert one(srv, 'Esha Das')['in_map'] == 1                                                                                   # and so does a correction
    assert json.dumps(mt.NEARBY) == before and mt.relation('production', 'sales') not in ('same', 'nearby')                       # Matching Candidates is untouched
    r = ok(post(srv, '/nearby', original=True, save=True))
    assert (r['join'], r['leave']) == (2, 4) and get(srv)['nearby']['original'] and 'Gita Verma' in names(get(srv))


def test_nearby_list_checks_its_input(srv):
    for d in ({}, {'function': 'boss', 'nearby': []}, {'function': 'sales'}, {'function': 'sales', 'nearby': ['x']}, {'function': 'sales', 'nearby': 'bd'}):
        assert post(srv, '/nearby', **d).status_code == 400
    ok(post(srv, '/nearby', function='sales', nearby=['sales', 'bd'], save=True))
    assert get(srv)['nearby']['list']['sales'] == ['bd']
    assert get(srv, OADMIN)['nearby']['original']                                                                                # another company keeps its own


# ── deleting a person ────────────────────────────────────────────────────
def feedback(srv, name, text, mid=J1, mine='skip', ai='open', reason='too junior', uid=ADMIN):
    ok(cl(srv, uid).post('/api/extension/screen/feedback', json={'mandate_id': mid, 'items': [
        {'key': 'k', 'name': name, 'text': text, 'ai_verdict': ai, 'ai_score': 70, 'ai_reason': name + ' fits', 'my_verdict': mine, 'reason': reason}]}))


def traces(srv, *words):
    """[(table, column)] where one of the words stands, in the whole database except the ATS profile itself."""
    con, out = srv.get_db(), set()
    try:
        for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            for r in con.execute('SELECT * FROM "%s"' % t).fetchall():
                for k in r.keys():
                    if any(w.lower() in str(r[k]).lower() for w in words):
                        out.add((t, k))
    finally:
        con.close()
    return sorted(out)


def past(srv, mid=J1):
    from modules import naukri_screen as ns
    with srv.app.test_request_context():
        from flask import session
        session['user_id'] = ADMIN
        con = srv.get_db()
        try:
            return ns.past_decisions(con, mid)
        finally:
            con.close()


ZED = real('Zedina Quorn', 'Zonal Zebra Sales Manager', 'Zebra Panels', 'MCCB').replace('Demo', 'Zebra Works', 1)
OLD_ZED = c('Zedina Quorn', 'Zebra Sales Manager', 'zebra MCB', 'Zebra Works')


def everywhere(srv):
    """Zedina in every place that keeps Naukri data. Returns (analysis id, person id)."""
    gid = screen(srv, rows(OLD_ZED, c('Bharat Nair', 'Sales Manager', 'MCB')))
    screen(srv, rows(OLD_ZED), mid=J2, day='2026-11-20')
    pid = one(srv, 'Zedina Quorn')['person_id']
    for r in q(srv, 'SELECT id, cards FROM ext_screen_runs'):
        cards = json.loads(r['cards'])
        cards[0]['reason'] = 'Wrong kind of role: Zedina sells zebra'
        q(srv, 'UPDATE ext_screen_runs SET cards=? WHERE id=?', json.dumps(cards), r['id'])
    feedback(srv, 'Zedina Quorn', OLD_ZED, reason='Zedina is junior'); feedback(srv, 'Bharat Nair', c('Bharat Nair', 'Sales Manager', 'MCB'))
    text = 'P\nRules\n' + past(srv) + 'End'
    assert 'Zedina' in text
    q(srv, "INSERT INTO ext_screen_prompts (company_id, hash, text) VALUES (?,'h1',?)", CO, text)
    q(srv, 'UPDATE ext_screen_runs SET system_prompt=? WHERE mandate_id=?', text, J2)                                           # old rows hold their own copy
    n = next(x['n'] for x in T.lst(srv, gid)['cards'] if x['name'] == 'Zedina Quorn')
    q(srv, "INSERT INTO sa_checks (company_id, group_id, mandate_id, person_id, run_id, card_no, opinion, reason, decision, decided_words, feedback_before) VALUES (?,?,?,?,1,0,'agree','Zedina ok','','yes Zedina','Zedina')", CO, gid, J1, pid)
    q(srv, "INSERT INTO sa_cv_list (company_id, group_id, mandate_id, list_no, position, person_id, reason) VALUES (?,?,?,1,1,?,'Zedina first')", CO, gid, J1, pid)
    ok(post(srv, '/%d/suggest' % pid, function='bd', reason='Zedina builds dealers', via='claude'))
    return gid, pid, n


def test_a_deleted_person_leaves_no_trace(srv):
    gid, pid, n = everywhere(srv)
    counts = lambda: ok(cl(srv).get('/api/sa/screening/%d/list' % gid))
    results = [ok(cl(srv).get('/api/screen-runs/%d' % gid))['counts'], len(q(srv, 'SELECT 1 FROM ra_sightings')), len(q(srv, 'SELECT 1 FROM screen_feedback')), len(q(srv, 'SELECT 1 FROM ra_people'))]
    p = ok(cl(srv).get('%s/%d/delete' % (MAP, pid)))
    assert (p['name'], p['cards'], p['screenings'], p['decisions'], p['ai_instructions'], p['checks'], p['in_ats'], p['same_name_other_people'], p['same_name_not_sure']) == ('Zedina Quorn', 2, 2, 1, 2, 2, None, 0, 0)
    assert len(traces(srv, 'zedina')) > 8                                                                                         # looking deletes nothing
    r = ok(post(srv, '/%d/delete' % pid, name='Zedina Quorn'))
    assert r['deleted'] == {'cards': 2, 'screenings': 2, 'decisions': 1, 'ai_instructions': 2, 'checks': 2} and r['still_in_the_ats'] is False
    assert traces(srv, 'zedina', 'quorn', 'zebra') == []
    # the numbers of old reports stay
    assert results == [ok(cl(srv).get('/api/screen-runs/%d' % gid))['counts'], len(q(srv, 'SELECT 1 FROM ra_sightings')), len(q(srv, 'SELECT 1 FROM screen_feedback')), len(q(srv, 'SELECT 1 FROM ra_people'))]
    # the others are complete
    text = q(srv, "SELECT text FROM ext_screen_prompts WHERE hash='h1'")[0][0]
    assert 'Bharat Nair' in text and '- (deleted person) => RECRUITER: SKIP\n' in text and text.endswith('End')
    assert names(get(srv)) == ['Bharat Nair'] and 'Bharat Nair' in past(srv) and past(srv).count('RECRUITER:') == 1               # the AI no longer learns from the empty decision
    # every screen that reads these screenings still opens
    assert [x['name'] for x in counts()['cards']] == ['Bharat Nair']
    for u in ('/api/sa/mandate/%d?analysis_id=%d' % (J1, gid), '/api/ra/mandate/%d/client-report' % J1, '/api/screen-runs/%d' % gid, '/api/ra/strings?mandate_id=%d' % J1):
        assert cl(srv).get(u).status_code == 200, u
    assert cl(srv).post('/api/sa/screening/%d/opened' % gid, json={'n': n, 'opened': True}).status_code == 410
    assert cl(srv).get('%s/%d/delete' % (MAP, pid)).status_code == 404 and post(srv, '/%d/delete' % pid, name='').status_code == 404


def test_the_skip_reason_of_the_client_report_stays(srv):
    from modules.ra_report import reason_kind
    gid, pid, _n = everywhere(srv)
    card = lambda: next(x for x in json.loads(q(srv, 'SELECT cards FROM ext_screen_runs WHERE group_id=?', gid)[0][0]) if x.get('verdict') == 'skip')
    was = reason_kind(card())
    ok(post(srv, '/%d/delete' % pid, name='Zedina Quorn'))
    assert card()['deleted'] and reason_kind(card()) == was == 'function'


def test_the_background_work_does_not_bring_them_back(srv):
    from modules import ra_people, sa_map
    _gid, pid, _n = everywhere(srv)
    ok(post(srv, '/%d/delete' % pid, name='Zedina Quorn'))
    q(srv, 'UPDATE sa_tag_runs SET rev=0')
    while sa_map.load_some():
        pass
    ra_people.load_some()
    assert traces(srv, 'zedina') == [] and not q(srv, 'SELECT 1 FROM sa_tags WHERE person_id=?', pid) and get(srv)['counts']['everyone'] == 1


def test_a_delete_during_tagging_wins(srv, monkeypatch):
    """The tagging has read the cards already when the admin deletes."""
    from modules import sa_map
    screen(srv, rows(OLD_ZED))
    pid, run = one(srv, 'Zedina Quorn')['person_id'], q(srv, 'SELECT id FROM ext_screen_runs')[0][0]
    lock = sa_map._lock

    def late(conn):
        monkeypatch.setattr(sa_map, '_lock', lock)
        ok(post(srv, '/%d/delete' % pid, name='Zedina Quorn'))
        lock(conn)
    monkeypatch.setattr(sa_map, '_lock', late)
    con = srv.get_db()
    try:
        sa_map.tag_run(con, run)
    finally:
        con.close()
    assert traces(srv, 'zedina', 'zebra') == [] and not q(srv, 'SELECT 1 FROM sa_tags')


def test_seen_again_is_a_new_person(srv):
    screen(srv, rows(OLD_ZED))
    pid = one(srv, 'Zedina Quorn')['person_id']
    ok(post(srv, '/%d/delete' % pid, name='Zedina Quorn'))
    screen(srv, rows(OLD_ZED), day='2026-11-20')
    new = one(srv, 'Zedina Quorn')
    assert new['person_id'] != pid and names(get(srv)) == ['Zedina Quorn'] and get(srv)['people'][0]['maybe_seen_twice'] is False


def test_the_ats_candidate_stays(srv):
    screen(srv, rows(OLD_ZED), sid=0)
    cid = T.add(srv, 'Zedina Quorn', 'Zebra Works', stage='Interested')
    pid = one(srv, 'Zedina Quorn')['person_id']
    row = lambda: dict(q(srv, 'SELECT * FROM candidates WHERE id=?', cid)[0])
    was, p = row(), ok(cl(srv).get('%s/%d/delete' % (MAP, pid)))
    assert p['in_ats']['candidate_id'] == cid
    assert ok(post(srv, '/%d/delete' % pid, name='Zedina Quorn'))['still_in_the_ats'] is True
    assert row() == was
    naukri = [t for t in traces(srv, 'zedina') if t[0].startswith(('ra_', 'sa_', 'ext_', 'screen_'))]
    assert naukri == []
    assert cl(srv).get('/api/sa/mandate/%d' % J1).status_code == 200


def test_someone_with_the_same_name_is_not_touched(srv):
    twin = c('Zedina Quorn', 'Quality Manager', 'testing', 'Other Mills', 'Delhi', '19y 0m')
    screen(srv, rows(OLD_ZED, twin))
    feedback(srv, 'Zedina Quorn', twin)
    pid = q(srv, "SELECT id FROM ra_people WHERE company='Zebra Works'")[0][0]
    p = ok(cl(srv).get('%s/%d/delete' % (MAP, pid)))
    assert (p['cards'], p['decisions'], p['same_name_other_people'], p['same_name_not_sure']) == (1, 0, 1, 1)                     # the admin is told
    ok(post(srv, '/%d/delete' % pid, name='Zedina Quorn'))
    assert traces(srv, 'zebra') == [] and [r['company'] for r in q(srv, "SELECT company FROM ra_people WHERE name<>''")] == ['Other Mills']
    assert 'Other Mills' in q(srv, 'SELECT card_text FROM screen_feedback')[0][0]


def test_a_batch_whose_people_were_never_saved_is_cleaned_too(srv):
    screen(srv, rows(OLD_ZED)); screen(srv, rows(OLD_ZED), day='2026-11-20')
    run = q(srv, 'SELECT MAX(id) FROM ext_screen_runs')[0][0]
    q(srv, 'DELETE FROM ra_sightings WHERE run_id=?', run); q(srv, "UPDATE ra_runs_done SET done_at='failed' WHERE run_id=?", run)
    pid = one(srv, 'Zedina Quorn')['person_id']
    assert ok(post(srv, '/%d/delete' % pid, name='Zedina Quorn'))['deleted']['cards'] == 2 and traces(srv, 'zedina') == []


def test_an_unconfirmed_cv_no_longer_offers_the_person(srv):
    screen(srv, rows(OLD_ZED))
    pid = one(srv, 'Zedina Quorn')['person_id']
    q(srv, "INSERT INTO sa_links (company_id, candidate_id, mandate_id, status, choices) VALUES (?,1,?,'unsure',?),(?,2,?,'unsure',?)",
      CO, J1, json.dumps([[pid, 1, 0]]), CO, J1, json.dumps([[pid, 1, 0], [pid + 1, 1, 1]]))
    ok(post(srv, '/%d/delete' % pid, name='Zedina Quorn'))
    assert [tuple(r) for r in q(srv, 'SELECT status, choices FROM sa_links WHERE candidate_id IN (1,2) ORDER BY candidate_id')] == [('none', '[]'), ('unsure', json.dumps([[pid + 1, 1, 1]]))]


def test_delete_needs_the_shown_name_and_no_running_screening(srv):
    screen(srv, rows(OLD_ZED))
    pid = one(srv, 'Zedina Quorn')['person_id']
    assert post(srv, '/%d/delete' % pid, name='Bharat Nair').status_code == 409 == post(srv, '/%d/delete' % pid).status_code
    q(srv, 'DELETE FROM ra_runs_done')                                                                                           # a batch waits to be saved
    assert post(srv, '/%d/delete' % pid, name='Zedina Quorn').status_code == 409 and one(srv, 'Zedina Quorn')


def test_a_failure_in_the_middle_deletes_nothing(srv, monkeypatch):
    from modules import sa_map_admin
    _gid, pid, _n = everywhere(srv)
    was = traces(srv, 'zedina')
    monkeypatch.setattr(sa_map_admin, 'real_user_id', lambda: 1 / 0)                                                             # the very last statement
    srv.app.config['PROPAGATE_EXCEPTIONS'] = False
    try:
        try:
            post(srv, '/%d/delete' % pid, name='Zedina Quorn')
        except ZeroDivisionError:
            pass
    finally:
        srv.app.config['PROPAGATE_EXCEPTIONS'] = None
    assert traces(srv, 'zedina') == was and one(srv, 'Zedina Quorn')


# ── AI for unclear functions ─────────────────────────────────────────────
class R:
    text = ''

    def __init__(self, body, code=200):
        self.status_code, self.body = code, body

    def json(self):
        return {'choices': [{'message': {'content': self.body}}]}


@pytest.fixture
def ai(srv, monkeypatch):
    sent, real_get = [], srv.get_setting
    ctl = {'sent': sent, 'answer': None}

    def call(key, payload, timeout=60, endpoint=''):
        u = payload['messages'][1]['content']
        sent.append((endpoint, u, payload['messages'][0]['content']))
        if ctl['answer']:
            return ctl['answer']()
        return R(json.dumps({'results': [{'n': int(n), 'function': '' if 'Mystery' in t else 'sales', 'products': ['lv']} for n, t in re.findall(r'(?m)^(\d+)\. (.*)$', u)]}))
    monkeypatch.setattr(srv, 'get_setting', lambda k, default='': 'k' if k == 'deepseek_api_key' else real_get(k, default))
    monkeypatch.setattr(srv, 'call_deepseek', call)
    return ctl


def unclear_page(srv, n=3):
    screen(srv, rows(*[c(x, 'Deputy Manager', 'dealers', 'Panel Works') for x in T.names(n)]))


def test_ai_for_unclear_people(srv, ai):
    screen(srv, rows(c('Asha Rao', 'Deputy Manager', 'dealers'), c('Bharat Nair', 'Mystery Manager', 'things'), c('Chitra Joshi', 'Production Manager', 'MCB'), real('Dev Pillai', 'Manager', 'Area Sales Management', 'Channel Sales')))
    u = get(srv)['unclear_ai']
    assert (u['people'], u['calls'], u['tagged'], u['no_answer'], u['spent_inr']) == (2, 1, 0, 0, 0) and u['cost_inr'] >= 1 and ai['sent'] == []       # guesses and clear titles are not sent
    assert post(srv, '/unclear/ask').status_code == 400 and ai['sent'] == []
    r = ok(post(srv, '/unclear/ask', yes=True))
    assert (r['asked'], r['tagged'], r['state']['people'], r['state']['no_answer']) == (2, 1, 0, 1)
    ep, sent, _s = ai['sent'][0]
    assert ep == 'sa-tag-unclear' and 'Deputy Manager' in sent and not any(w in sent for w in ('Asha', 'Rao', 'Bharat', 'Nair', 'Pune', 'Chitra'))      # no name, no city
    a = one(srv, 'Asha Rao')
    assert (a['function'], a['function_from'], a['needs_check'], a['in_map'], a['products']) == ('sales', 'ai_check', 1, 1, ',lv,')
    x = {p['name']: p['tag'] for p in get(srv, show='check')['people']}['Asha Rao']
    assert x['guess'] and x['ai_says'] is None and names(get(srv, show='unclear')) == ['Bharat Nair']
    assert ok(post(srv, '/unclear/ask', yes=True))['asked'] == 0 and len(ai['sent']) == 1                                         # nobody is paid for twice


def test_ai_answers_stay_a_guess_until_the_admin_decides(srv, ai):
    from modules import sa_map
    unclear_page(srv, 2)
    ok(post(srv, '/unclear/ask', yes=True))
    q(srv, 'UPDATE sa_tag_runs SET rev=0'); sa_map.load_some()                                                                   # tagged again by code
    screen(srv, rows(c('Asha Rao', 'Deputy Manager', 'dealers', 'Panel Works')), day='2026-11-20')                                 # and seen again
    a = one(srv, 'Asha Rao')
    assert (a['function'], a['function_from'], a['needs_check']) == ('sales', 'ai_check', 1)
    ok(post(srv, '/%d/tag' % a['person_id'], function='sales'))
    assert one(srv, 'Asha Rao')['function_from'] == 'admin' and one(srv, 'Asha Rao')['needs_check'] == 0


def test_an_admin_tag_set_during_the_call_stays(srv, ai):
    unclear_page(srv, 1)
    pid = one(srv, 'Asha Rao')['person_id']

    def slow():
        ok(post(srv, '/%d/tag' % pid, function='quality'))
        return R('{"results":[{"n":1,"function":"sales","products":[]}]}')
    ai['answer'] = slow
    assert ok(post(srv, '/unclear/ask', yes=True))['tagged'] == 0 and one(srv, 'Asha Rao')['function'] == 'quality'


def test_a_person_deleted_during_the_call_stays_deleted(srv, ai):
    unclear_page(srv, 1)
    pid = one(srv, 'Asha Rao')['person_id']

    def slow():
        ok(post(srv, '/%d/delete' % pid, name='Asha Rao'))
        return R('{"results":[{"n":1,"function":"sales","products":[]}]}')
    ai['answer'] = slow
    assert ok(post(srv, '/unclear/ask', yes=True))['tagged'] == 0
    assert not q(srv, 'SELECT 1 FROM sa_tags') and not q(srv, 'SELECT 1 FROM sa_ai_asked')


def test_batches_two_pages_and_failures(srv, ai):
    unclear_page(srv, 30)
    seen = []

    def second_page():                                                                                                           # another open page asks at the same moment
        ai['answer'] = None
        seen.append(ok(post(srv, '/unclear/ask', yes=True))['asked'])
        return R('no json at all')
    ai['answer'] = second_page
    r = ok(post(srv, '/unclear/ask', yes=True))
    assert (r['asked'], r['tagged'], seen, r['state']['people'], r['state']['no_answer']) == (25, 0, [5], 0, 25)                    # paid and unreadable: not sent again
    q(srv, 'DELETE FROM sa_ai_asked')
    ai['answer'] = lambda: R('', 500)
    assert post(srv, '/unclear/ask', yes=True).status_code == 502 and get(srv)['unclear_ai']['people'] == 25                       # refused: they can be asked later
    q(srv, "INSERT INTO sa_ai_asked (person_id, company_id, status, at) SELECT person_id, company_id, 'asking', '2026-01-01T00:00:00' FROM sa_tags WHERE function=''")
    assert get(srv)['unclear_ai']['people'] == 25                                                                                 # a restart in the middle of a call


def test_the_cost_follows_the_ai_in_use(srv, ai, monkeypatch):
    unclear_page(srv, 30)
    cheap = get(srv)['unclear_ai']
    monkeypatch.setattr(srv, 'ai_provider', lambda: 'gemini')
    g = get(srv)['unclear_ai']
    assert cheap['ai'] == 'DeepSeek' and g['ai'] == 'Google Gemini' and g['cost_inr'] >= cheap['cost_inr'] and g['calls'] == 2
    q(srv, "INSERT INTO api_usage (company_id, provider, endpoint, cost_usd) VALUES (?,'gemini','sa-tag-unclear',0.01),(?,'gemini','sa-tag-unclear',5)", CO, OTHER)
    assert get(srv)['unclear_ai']['spent_inr'] == round(0.01 * float(srv.get_setting('billing_usd_inr', '88')), 2)


# ── who may do it ────────────────────────────────────────────────────────
def test_only_the_admin_on_the_screen(srv, ai):
    unclear_page(srv, 1)
    pid = one(srv, 'Asha Rao')['person_id']
    todo = (('/nearby', dict(function='sales', nearby=[], save=True)), ('/%d/delete' % pid, dict(name='Asha Rao')), ('/unclear/ask', dict(yes=True)))
    for path, d in todo:
        assert post(srv, path, via='claude', **d).status_code == 403
        assert all(post(srv, path, uid, **d).status_code in (401, 403) for uid in (RIYA, FREE)), path
    assert all(cl(srv, uid).get('%s/%d/delete' % (MAP, pid)).status_code in (401, 403, 404) for uid in (RIYA, FREE, OADMIN))
    assert post(srv, '/%d/delete' % pid, OADMIN, name='Asha Rao').status_code == 404
    assert ok(post(srv, '/unclear/ask', OADMIN, yes=True))['asked'] == 0
    assert ai['sent'] == [] and one(srv, 'Asha Rao')['function'] == '' and get(srv)['nearby']['original']


def test_claude_does_not_get_the_new_parts(srv):
    screen(srv, rows(*M.PAGE))
    assert not {'nearby', 'unclear_ai'} & set(get(srv, brief=1))
