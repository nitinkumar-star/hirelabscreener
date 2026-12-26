"""
Research Agent, Wave 2: rule book (modules/ra_rules.py).
Made-up people only. Real server.py and migrations; the AI is a fake.
Run:   pytest test_ra_rules.py -q
"""
import json
import os
import sqlite3
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

CO, OTHER = 9471, 9472
ADMIN, RIYA, OADMIN, FREE = 94701, 94702, 94703, 94704
J1, J2, J3, JO = 947101, 947102, 947104, 947103
EXT = '/api/extension/screen'


@pytest.fixture(scope='module')
def srv():
    os.environ.setdefault('DATA_DIR', tempfile.mkdtemp(prefix='rr_'))
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        import server
    server.app.config['TESTING'] = True
    c = server.get_db(); now = server.ts()

    def ins(t, **kw):
        c.execute(f"INSERT OR REPLACE INTO {t} ({','.join(kw)}) VALUES ({','.join('?' * len(kw))})", list(kw.values()))
    ins('companies', id=CO, name='Rule Co', status='active', created_at=now)
    ins('companies', id=OTHER, name='Rule Other', status='active', created_at=now)
    for uid, un, co, adm, role in ((ADMIN, 'rr_admin', CO, 1, 'user'), (RIYA, 'rr_riya', CO, 0, 'user'), (OADMIN, 'rr_other', OTHER, 1, 'user'),
                                   (FREE, 'rr_free', CO, 0, 'freelancer_sourcer')):
        ins('users', id=uid, username=un, password_hash='x', display_name=un, role=role, status='approved', company_id=co,
            is_company_admin=adm, created_at=now)
    for mid, co, who, role in ((J1, CO, RIYA, 'LV Sales Manager'), (J2, CO, ADMIN, 'LV Area Sales'), (J3, CO, ADMIN, 'Solar Design'), (JO, OTHER, OADMIN, 'X')):
        ins('mandates', id=mid, role=role, client='Demo Client', status='active', owner_id=co, assigned_user_id=who, created_at=now)
    c.execute("INSERT OR IGNORE INTO mandate_assignees (company_id, mandate_id, user_id, is_primary, added_by, added_at, is_active) VALUES (?,?,?,1,?,?,1)",
              (CO, J1, RIYA, RIYA, now))
    c.commit(); c.close()
    yield server


@pytest.fixture(autouse=True)
def fresh(srv, monkeypatch):
    from modules import naukri_screen as ns, ra_rules
    c = srv.get_db()
    c.execute('DROP TRIGGER ra_rule_versions_keep')
    for t in ('ra_rules', 'ra_rule_versions', 'ra_job_family', 'ra_rule_checks', 'ext_screen_rules', 'ext_screen_runs'):
        c.execute('DELETE FROM ' + t)
    ra_rules.migrate(c)
    c.close()
    ns._rl.clear()
    monkeypatch.setattr(ns, '_deepseek_key', lambda core: 'k')


def cl(srv, uid=ADMIN):
    c = srv.app.test_client()
    with c.session_transaction() as s:
        s['user_id'] = uid
    return c


def ok(r):
    j = r.get_json()
    assert r.status_code == 200 and j['ok'], j
    return j


def book(srv, mid=J1):
    return ok(cl(srv).get('/api/ra/mandate/%d/rules' % mid))


def fam(srv, *mids, name='LV Sales'):
    for m in mids:
        ok(cl(srv).post('/api/ra/mandate/%d/family' % m, json={'family': name}))


def add(srv, level, text, mid=J1):
    return ok(cl(srv).post('/api/ra/rules', json={'level': level, 'mandate_id': mid, 'text': text}))['rule']


def suggest(srv, code=200, **kw):
    r = cl(srv).post('/api/ra/rules/suggest', json=dict({'level': 'position', 'mandate_id': J1, 'text': 'Skip dealers', 'reason': '3 of 4 were dealers', 'via': 'claude'}, **kw))
    assert r.status_code == code, r.get_json()
    return r.get_json().get('suggestion')


def ext(srv, rules, mid=J1, uid=ADMIN):
    return cl(srv, uid).post(EXT + '/rules', json={'mandate_id': mid, 'rules': rules})


def ext_rules(srv, mid=J1):
    return ok(cl(srv).get(EXT + '/state?mandate_id=%d' % mid))['rules']


CARDS = [{'key': 'a', 'name': 'Asha Verma', 'text': 'Asha Verma\n6y 0m\n₹ 9 Lacs\nPune\nCurrent\nSales Manager at ABB India\nKey skills\nMCB, MCCB'}]


def screen(srv, monkeypatch, mid=J1, uid=ADMIN, **ai):
    """One real screening; returns (instructions the AI got, answer)."""
    from modules import naukri_screen as ns
    seen = []

    def fake(core, key, system, chunks, facts):
        seen.append(system)
        return [({'results': [dict({'key': c['key'], 'role_fit': 4, 'domain_fit': 4, 'core_fit': 3, 'rule_break': '', 'budget_ok_by_rule': False,
                                    'reason': 'ok', 'flags': []}, **ai) for c in ch]}, None) for ch in chunks]
    monkeypatch.setattr(ns, '_screen_chunks', fake)
    return seen, ok(cl(srv, uid).post(EXT, json={'mandate_id': mid, 'profiles': CARDS}))


def section(prompt):
    return prompt.split("RECRUITER'S RULES FOR THIS JOB:\n")[1].split('\nTHE JOB:')[0]


# ── what the AI reads ─────────────────────────────────────────────────────
def test_a_family_rule_is_used_on_two_jobs_and_can_be_switched_off(srv, monkeypatch):
    fam(srv, J1, J2)
    r = add(srv, 'family', 'Skip people who only sell cables')
    for mid in (J1, J2):
        seen, j = screen(srv, monkeypatch, mid)
        assert 'Skip people who only sell cables' in seen[0] and j['rules_used'] == 1
    assert 'cables' not in section(screen(srv, monkeypatch, J3)[0][0])           # another family
    ok(cl(srv).put('/api/ra/rules/%d' % r['id'], json={'status': 'off'}))
    for mid in (J1, J2):
        assert 'cables' not in section(screen(srv, monkeypatch, mid)[0][0])
    ok(cl(srv).put('/api/ra/rules/%d' % r['id'], json={'status': 'active'}))
    ok(cl(srv).post('/api/ra/mandate/%d/family' % J1, json={'family': ''}))
    assert 'cables' not in section(screen(srv, monkeypatch, J1)[0][0]) and 'cables' in section(screen(srv, monkeypatch, J2)[0][0])


def test_old_position_rules_give_exactly_the_old_prompt(srv, monkeypatch):
    from modules import naukri_screen as ns
    ok(ext(srv, ['Minimum 6 years in LV', 'Skip dealers']))
    assert section(screen(srv, monkeypatch)[0][0]).strip() == '1. Minimum 6 years in LV\n2. Skip dealers' == ns._rules_text(['Minimum 6 years in LV', 'Skip dealers'])
    ok(ext(srv, []))
    assert section(screen(srv, monkeypatch)[0][0]).strip() == '(none yet)'


def test_order_of_the_levels(srv, monkeypatch):
    fam(srv, J1)
    add(srv, 'all', 'Skip fake profiles'); add(srv, 'family', 'Minimum 4 years'); add(srv, 'position', 'Minimum 6 years'); add(srv, 'all', 'minimum 6 YEARS')
    s = section(screen(srv, monkeypatch)[0][0])
    assert s.startswith('If two rules disagree, the position rule wins')
    assert s.index('1. Minimum 6 years') < s.index('FAMILY RULES (LV Sales):\n2. Minimum 4 years') < s.index('RULES FOR ALL POSITIONS:\n3. Skip fake')
    assert 'minimum 6 YEARS' not in s                                            # the same rule is sent once


def test_a_company_rule_can_relax_the_budget(srv, monkeypatch):
    c = srv.get_db(); c.execute('UPDATE mandates SET ctc_max=5 WHERE id=?', (J1,)); c.commit(); c.close()
    try:
        assert screen(srv, monkeypatch, budget_ok_by_rule=True)[1]['results'][0]['verdict'] == 'skip'
        add(srv, 'all', 'Budget may stretch to 10 LPA')
        assert screen(srv, monkeypatch, budget_ok_by_rule=True)[1]['results'][0]['verdict'] != 'skip'
    finally:
        c = srv.get_db(); c.execute('UPDATE mandates SET ctc_max=0 WHERE id=?', (J1,)); c.commit(); c.close()


def test_the_ai_check_in_matching_reads_them_too(srv):
    from modules import matching
    fam(srv, J1)

    def system():
        with srv.app.test_request_context():
            from flask import session
            session['user_id'] = ADMIN
            c = srv.get_db()
            try:
                m = c.execute('SELECT * FROM mandates WHERE id=?', (J1,)).fetchone()
                return matching._ai_system(c, srv, m)[0], matching._ai_job_hash(c, srv, m)
            finally:
                c.close()
    before = system()
    add(srv, 'family', 'Skip people who only sell cables')
    after = system()
    assert 'cables' not in before[0] and 'cables' in after[0] and before[1] != after[1]     # old results are asked again


# ── the extension and history ─────────────────────────────────────────────
def test_the_extension_list_and_the_rule_book_stay_the_same(srv):
    ok(ext(srv, ['Skip dealers', 'Minimum 6 years'], uid=RIYA))
    a, b = book(srv)['rules']['position']
    assert (a['text'], a['changed_by'], a['changed_via']) == ('Skip dealers', 'rr_riya', 'extension')
    ok(ext(srv, ['Skip dealers and traders', 'Minimum 6 years']))                # reworded in the extension
    h = ok(cl(srv).get('/api/ra/rules/%d' % a['id']))
    assert [v['text'] for v in h['versions']] == ['Skip dealers and traders', 'Skip dealers'] and h['versions'][1]['by'] == 'rr_riya'
    ok(ext(srv, ['Skip dealers and traders']))                                   # removed: kept here as off
    assert [(r['text'], r['status']) for r in book(srv)['rules']['position']] == [('Skip dealers and traders', 'active'), ('Minimum 6 years', 'off')]
    c = cl(srv)
    ok(c.put('/api/ra/rules/%d' % b['id'], json={'status': 'active'}))           # and the other way round
    ok(c.put('/api/ra/rules/%d' % a['id'], json={'text': 'Skip all dealers'}))
    assert ext_rules(srv) == ['Skip all dealers', 'Minimum 6 years']
    ok(c.post('/api/ra/rules/%d/restore' % a['id'], json={'version': 1}))
    assert ext_rules(srv) == ['Skip dealers', 'Minimum 6 years']
    ok(ext(srv, ['Skip dealers', 'Minimum 6 years', 'New one']))
    assert len(book(srv)['rules']['position']) == 3


def test_rules_from_before_get_a_history_and_the_chat_stays(srv):
    c = srv.get_db()
    c.execute("INSERT INTO ext_screen_rules (company_id, mandate_id, rules, chat, updated_by, updated_at) VALUES (?,?,?,?,?,'2026-01-05T10:00:00')",
              (CO, J1, json.dumps(['Old rule']), json.dumps([{'role': 'me', 'text': 'hello'}]), RIYA))
    c.commit(); c.close()
    r = book(srv)['rules']['position'][0]
    assert (r['text'], r['changed_by'], r['changed_at'], r['version']) == ('Old rule', 'rr_riya', '2026-01-05T10:00:00', 1)
    book(srv); add(srv, 'position', 'Second rule')
    st = ok(cl(srv).get(EXT + '/state?mandate_id=%d' % J1))
    assert st['rules'] == ['Old rule', 'Second rule'] and st['chat'][0]['text'] == 'hello'
    assert len(ok(cl(srv).get('/api/ra/rules/%d' % r['id']))['versions']) == 1
    c = srv.get_db()
    with pytest.raises(sqlite3.DatabaseError):
        c.execute('DELETE FROM ra_rule_versions')
    c.close()


def test_a_history_problem_never_loses_the_rules(srv, monkeypatch):
    from modules import ra_rules
    with monkeypatch.context() as mp:
        mp.setattr(ra_rules, '_insert', lambda *a, **k: 1 / 0)
        ok(ext(srv, ['Skip dealers']))
    assert ext_rules(srv) == ['Skip dealers'] and book(srv)['rules']['position'][0]['text'] == 'Skip dealers'


def test_no_rule_is_dropped_silently(srv, monkeypatch):
    from modules import naukri_screen as ns
    full = ['Rule number %d' % i for i in range(25)]
    ok(ext(srv, full))
    r = ext(srv, full + ['One more'])
    assert r.status_code == 400 and '25' in r.get_json()['error'] and ext_rules(srv) == full
    assert ext(srv, ['x' * 241]).status_code == 400
    c = cl(srv)
    assert c.post('/api/ra/rules', json={'level': 'position', 'mandate_id': J1, 'text': 'One more'}).status_code == 409
    assert '240' in c.post('/api/ra/rules', json={'level': 'all', 'text': 'x' * 241}).get_json()['error']
    for i in range(15):
        add(srv, 'all', 'Company rule %d' % i)
    j = c.post('/api/ra/rules', json={'level': 'all', 'text': 'Company rule 16'})
    assert j.status_code == 409 and 'limit' in j.get_json()['error']

    def answer(rules):
        class R:
            status_code = 200
            json = staticmethod(lambda: {'choices': [{'message': {'content': json.dumps({'reply': 'Added.', 'rules': rules, 'changed': True})}}]})
        monkeypatch.setattr(srv, 'call_deepseek', lambda *a, **k: R())
        return ok(c.post(EXT + '/chat', json={'mandate_id': J1, 'message': 'add one more'}))
    monkeypatch.setattr(ns, '_core', lambda: srv)
    j = answer(full + ['One more'])
    assert 'Not saved' in j['reply'] and not j['changed'] and ext_rules(srv) == full
    j = answer(full[:3] + ['Company rule 1', 'Chat rule'])                       # a company rule is not copied into the job
    assert j['changed'] and j['rules'] == full[:3] + ['Chat rule']


# ── suggestions ───────────────────────────────────────────────────────────
def test_a_suggestion_works_only_after_approval(srv, monkeypatch):
    s = suggest(srv)
    assert ext_rules(srv) == [] and 'dealers' not in section(screen(srv, monkeypatch)[0][0])
    c, u = cl(srv), '/api/ra/rules/%d' % s['id']
    assert c.post(u + '/approve', json={'via': 'claude'}).status_code == 403
    assert c.put(u, json={'status': 'active'}).status_code == 409                # no way around the approval
    assert c.post('/api/ra/rules', json={'level': 'all', 'text': 'By Claude', 'via': 'claude'}).status_code == 403
    suggest(srv, 409)                                                            # the same one twice
    suggest(srv, 400, text='Another rule', reason='')
    ok(c.post(u + '/approve', json={}))
    assert ext_rules(srv) == ['Skip dealers'] and 'dealers' in section(screen(srv, monkeypatch)[0][0])
    assert c.post(u + '/reject', json={}).status_code == 409
    x = suggest(srv, text='Skip juniors')
    ok(c.post('/api/ra/rules/%d/reject' % x['id'], json={}))
    assert book(srv)['suggestions'] == [] and ext_rules(srv) == ['Skip dealers']


def test_a_suggested_change_becomes_a_new_version(srv):
    r = add(srv, 'position', 'Minimum 6 years')
    s = suggest(srv, text='Minimum 5 years', replaces=r['id'])
    assert book(srv)['suggestions'][0]['old_text'] == 'Minimum 6 years'
    ok(cl(srv).post('/api/ra/rules/%d/approve' % s['id'], json={}))
    now = book(srv)['rules']['position']
    assert [(x['id'], x['text'], x['version']) for x in now] == [(r['id'], 'Minimum 5 years', 2)] and ext_rules(srv) == ['Minimum 5 years']
    s = suggest(srv, text='Minimum 4 years', replaces=r['id'])
    ok(cl(srv).put('/api/ra/rules/%d' % r['id'], json={'text': 'Minimum 8 years'}))      # my own change comes first
    assert book(srv)['suggestions'][0]['outdated'] is True
    assert cl(srv).post('/api/ra/rules/%d/approve' % s['id'], json={}).status_code == 409 and ext_rules(srv) == ['Minimum 8 years']


def test_family_must_be_confirmed(srv):
    ok(cl(srv).post('/api/ra/strings', json={'mandate_id': J1, 'text': 'abc AND def', 'family': 'LV Sales'}))
    b = book(srv)
    assert b['family'] == '' and b['suggested_family'] == 'LV Sales'
    assert cl(srv).post('/api/ra/rules', json={'level': 'family', 'mandate_id': J1, 'text': 'Some rule'}).status_code == 409
    fam(srv, J1, J2)
    b = book(srv)
    assert b['family'] == 'LV Sales' and b['jobs'] == {'all': 3, 'family': 2}


# ── conflicts ─────────────────────────────────────────────────────────────
def test_conflicts(srv, monkeypatch):
    from modules import naukri_screen as ns
    a, b = add(srv, 'all', 'Never above 15 LPA'), add(srv, 'position', 'Budget up to 18 LPA')
    s = suggest(srv, text='Budget up to 12 LPA')
    assert book(srv)['conflicts_checked'] is False
    monkeypatch.setattr(ns, '_ask_deepseek', lambda *x, **k: {'conflicts': [
        {'a': a['id'], 'b': b['id'], 'why': 'Different budget'}, {'a': b['id'], 'b': a['id']}, {'a': b['id'], 'b': s['id'], 'why': 'x'}, {'a': 1, 'b': b['id']}, 'junk']})
    got = ok(cl(srv).post('/api/ra/mandate/%d/rules/check' % J1, json={}))['conflicts']
    assert [x['wins'] for x in got] == [b['id'], b['id']]                        # position over all; my rule over the suggestion
    assert len(book(srv)['conflicts']) == 2
    ok(cl(srv).put('/api/ra/rules/%d' % a['id'], json={'status': 'off'}))        # rules changed: the old answer is not shown
    j = book(srv)
    assert j['conflicts'] == [] and j['conflicts_checked'] is False
    monkeypatch.setattr(ns, '_ask_deepseek', lambda *x, **k: 1 / 0)
    r = cl(srv).post('/api/ra/mandate/%d/rules/check' % J1, json={})
    assert r.status_code == 502 and 'saved' in r.get_json()['error']


# ── what a saved screening keeps, and who sees it ─────────────────────────
def test_each_screening_keeps_its_rules_and_recruiters_do_not_see_company_rules(srv, monkeypatch):
    fam(srv, J1)
    r = add(srv, 'family', 'Skip people who only sell cables'); add(srv, 'position', 'Minimum 6 years')
    _, j = screen(srv, monkeypatch, uid=RIYA)
    assert j['rules_used'] == 2 and 'cables' not in json.dumps(j)
    ok(cl(srv).put('/api/ra/rules/%d' % r['id'], json={'text': 'Skip cable sellers'}))
    u = '/api/screen-runs/%d' % j['analysis_id']
    a = cl(srv).get(u).get_json()
    assert a['rules'] == ['Minimum 6 years'] and [(x['text'], x['version']) for x in a['company_rules']] == [('Skip people who only sell cables', 1)]
    assert 'only sell cables' in a['instructions_to_ai'][0]
    assert cl(srv, RIYA).get(u).status_code == 403                               # modules/access.py refuses it already
    from modules import shared
    with monkeypatch.context() as mp:                                            # second lock, should that ever be opened
        mp.setattr(shared, 'is_company_admin', lambda: False)
        for q in ('', '?format=md', '?format=csv', '?format=json&download=1'):
            t = cl(srv).get(u + q).get_data(as_text=True)
            assert 'Asha Verma' in t and 'cables' not in t, q
        assert '1 company rules were also used' in cl(srv).get(u).get_json()['instructions_to_ai'][0]
    assert 'only sell cables' in cl(srv).get(u + '?format=md').get_data(as_text=True)


def test_who_can_use_it(srv):
    r, s = add(srv, 'all', 'Skip fake profiles'), suggest(srv)
    for uid in (RIYA, FREE):
        c = cl(srv, uid)
        for p in ('mandate/%d/rules' % J1, 'rules/%d' % r['id']):
            assert c.get('/api/ra/' + p).status_code == 403
        for p in ('rules', 'rules/suggest', 'rules/%d/approve' % s['id'], 'mandate/%d/family' % J1, 'mandate/%d/rules/check' % J1):
            assert c.post('/api/ra/' + p, json={'level': 'all', 'text': 'abc', 'reason': 'x'}).status_code == 403, p
    ok(ext(srv, ['Rule by Riya'], uid=RIYA))                                     # the job's own rules, as before
    o = cl(srv, OADMIN)
    assert o.get('/api/ra/mandate/%d/rules' % J1).status_code in (403, 404)
    for p in ('rules/%d/approve' % s['id'], 'rules/%d/restore' % r['id']):
        assert o.post('/api/ra/' + p, json={'version': 1}).status_code in (403, 404)
    assert o.put('/api/ra/rules/%d' % r['id'], json={'text': 'hacked'}).status_code in (403, 404)
    assert o.post('/api/ra/rules/suggest', json={'text': 'hacked', 'reason': 'x', 'replaces': r['id']}).status_code == 404
    assert ok(o.get('/api/ra/mandate/%d/rules' % JO))['rules'] == {'position': [], 'family': [], 'all': []}


def test_connector_tools(srv, monkeypatch):
    import mcp_server as mcp

    class Ats:
        uid = ADMIN

        def _do(self, r):
            if r.status_code >= 400:
                raise mcp.ATSHTTPError(r.status_code, r.get_data())
            return r.get_json()

        def get(self, path, params=None):
            return self._do(cl(srv, self.uid).get(path, query_string=params))

        def post(self, path, payload=None):
            return self._do(cl(srv, self.uid).post(path, json=payload))
    ats = Ats()
    monkeypatch.setattr(mcp, 'ats', ats)
    monkeypatch.setattr(mcp, 'ALLOW_WRITES', True)

    def rpc(method, **params):
        return mcp._handle_rpc({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params})['result']

    def call(name, **args):
        r = rpc('tools/call', name=name, arguments=args)
        t = r['content'][0]['text']
        return t if r.get('isError') else json.loads(t)
    r = add(srv, 'position', 'Minimum 6 years')
    assert call('ra_active_rules', mandate_id=J1)['rules']['position'][0]['text'] == 'Minimum 6 years'
    s = call('ra_suggest_rule', text='Minimum 5 years', reason='Too few people', replaces_id=r['id'])
    assert s['suggestion']['status'] == 'suggested' and 'approves' in s['note'] and ext_rules(srv) == ['Minimum 6 years']
    ats.uid = RIYA
    assert '403' in call('ra_active_rules', mandate_id=J1)
    ats.uid = ADMIN
    names = {t['name'] for t in rpc('tools/list')['tools']}
    assert not [n for n in names if 'approve' in n and 'rule' in n]
    monkeypatch.setattr(mcp, 'ALLOW_WRITES', False)
    names = {t['name'] for t in rpc('tools/list')['tools']}
    assert 'ra_active_rules' in names and 'ra_suggest_rule' not in names
