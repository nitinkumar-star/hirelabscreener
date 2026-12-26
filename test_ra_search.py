"""
Research Agent, Wave 1: search history (modules/ra_search.py, ra_people.py).
Made-up people only. Real server.py and migrations; the AI is a fake.
Run:   pytest test_ra_search.py -q
"""
import json
import os
import sqlite3
import sys
import tempfile
import threading

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

CO, OTHER = 9461, 9462
ADMIN, RIYA, OADMIN, FREE = 94601, 94602, 94603, 94604
J1, J2, JO = 946101, 946102, 946103


@pytest.fixture(scope='module')
def srv():
    os.environ.setdefault('DATA_DIR', tempfile.mkdtemp(prefix='ra_'))
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        import server
    server.app.config['TESTING'] = True
    c = server.get_db(); now = server.ts()

    def ins(t, **kw):
        c.execute(f"INSERT OR REPLACE INTO {t} ({','.join(kw)}) VALUES ({','.join('?' * len(kw))})", list(kw.values()))
    ins('companies', id=CO, name='RA Co', status='active', created_at=now)
    ins('companies', id=OTHER, name='RA Other', status='active', created_at=now)
    for uid, un, co, adm, role in ((ADMIN, 'ra_admin', CO, 1, 'user'), (RIYA, 'ra_riya', CO, 0, 'user'), (OADMIN, 'ra_other', OTHER, 1, 'user'),
                                   (FREE, 'ra_free', CO, 0, 'freelancer_sourcer')):
        ins('users', id=uid, username=un, password_hash='x', display_name=un, role=role, status='approved', company_id=co,
            is_company_admin=adm, created_at=now)
    for mid, co, who in ((J1, CO, RIYA), (J2, CO, ADMIN), (JO, OTHER, OADMIN)):
        ins('mandates', id=mid, role='LV Sales Manager', client='Demo Client', status='active', owner_id=co, assigned_user_id=who, created_at=now)
    c.execute("INSERT OR IGNORE INTO mandate_assignees (company_id, mandate_id, user_id, is_primary, added_by, added_at, is_active) VALUES (?,?,?,1,?,?,1)",
              (CO, J1, RIYA, RIYA, now))
    c.commit(); c.close()
    yield server


@pytest.fixture(autouse=True)
def fresh(srv):
    c = srv.get_db()
    c.execute('DROP TRIGGER ra_strings_keep')
    for t in ('ra_strings', 'ra_string_events', 'ra_families', 'ra_people', 'ra_people_words', 'ra_sightings', 'ra_runs_done', 'ext_screen_runs'):
        c.execute('DELETE FROM ' + t)
    from modules import ra_search
    ra_search.migrate(c)
    c.close()


def cl(srv, uid=ADMIN):
    c = srv.app.test_client()
    with c.session_transaction() as s:
        s['user_id'] = uid
    return c


def ok(r):
    j = r.get_json()
    assert r.status_code == 200 and j['ok'], j
    return j


def draft(srv, text='"LV switchgear" AND sales', mid=J1, **kw):
    return ok(cl(srv).post('/api/ra/strings', json=dict({'mandate_id': mid, 'text': text, 'family': 'LV Sales'}, **kw)))['string']


def approve(srv, s):
    return ok(cl(srv).post('/api/ra/strings/%d/approve' % s['id'], json={'confirmed': True}))['string']


def ready(srv, text='"LV switchgear" AND sales', mid=J1, total=120, **kw):
    s = approve(srv, draft(srv, text, mid, **kw))
    return ok(cl(srv).post('/api/ra/strings/%d/searched' % s['id'], json={'total_results': total}))['string']


def card(name, company='ABB India', exp='6y 0m', city='Pune', title='Sales Manager', extra=''):
    return '%s\n%s  ₹ 9 Lacs  %s\nCurrent: %s at %s\nPrevious: Engineer at Havells\nKey skills: MCB, MCCB\n%s' % (name, exp, city, title, company, extra)


def paste(srv, cards, mid=J1, verdict='open', uid=ADMIN, string_id=None):
    """Save one batch as a screening does. Returns (analysis id, batch id)."""
    from modules import ra_search, screen_runs
    with srv.app.test_request_context():
        from flask import session
        session['user_id'] = uid
        conn = srv.get_db()
        try:
            sid = ra_search.string_for_page(conn, mid) if string_id is None else string_id
            info = {}
            gid = screen_runs.save_run(conn, {'id': mid}, [{'key': str(i), 'name': t.split('\n')[0]} for i, t in enumerate(cards)],
                                       [{'key': str(i), 'text': t} for i, t in enumerate(cards)],
                                       [{'key': str(i), 'verdict': verdict, 'score': 70} for i in range(len(cards))], 'P', [], {}, sid, info)
            return gid, info.get('run_id')
        finally:
            conn.close()


def results(srv, s):
    return ok(cl(srv).get('/api/ra/strings/%d' % s['id']))['string']['results']


def rowcount(srv, table):
    c = srv.get_db()
    try:
        return c.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0]
    finally:
        c.close()


A, B, C = card('Asha Verma'), card('Bharat Iyer', 'Siemens'), card('Chitra Nair', 'Legrand')


# ── the register ──────────────────────────────────────────────────────────
def test_numbers_families_and_repeats(srv):
    a, b = draft(srv, reason='Start'), draft(srv, '“lv SWITCHGEAR”  and Sales', J2)
    assert (a['number'], b['number'], a['status']) == ('LVS-001', 'LVS-002', 'Draft')
    assert a['repeat_of'] == '' and b['repeat_of'] == 'LVS-001'                 # same words, other quotes and capitals
    x = draft(srv, 'solar AND epc', family='Solar Project Management')
    y = draft(srv, 'solar AND pump', family='Solar Pump Marketing')              # the code is taken: another one
    assert (x['number'], y['number']) == ('SPM-001', 'SPM2-001')
    assert draft(srv, 'z AND z', family='lvs')['number'] == 'LVS-003'            # by code
    h = ok(cl(srv).get('/api/ra/strings?family=LV Sales&limit=2'))
    assert [s['number'] for s in h['strings']] == ['LVS-003', 'LVS-002'] and h['total'] == 3 and h['next_offset'] == 2
    assert [s['number'] for s in ok(cl(srv).get('/api/ra/strings?mandate_id=%d' % J2))['strings']] == ['LVS-002']
    for bad in ({'text': ''}, {'text': 'x' * 6001}, {'family': ''}, {'mandate_id': JO}):
        assert cl(srv).post('/api/ra/strings', json=dict({'mandate_id': J1, 'text': 'abc', 'family': 'F'}, **bad)).status_code in (400, 404)


def test_an_approved_text_never_changes_and_nothing_is_deleted(srv):
    s = draft(srv)
    e = ok(cl(srv).put('/api/ra/strings/%d' % s['id'], json={'text': 'better AND text'}))['string']
    assert e['text'] == 'better AND text'
    approve(srv, s)
    assert cl(srv).put('/api/ra/strings/%d' % s['id'], json={'text': 'changed'}).status_code == 409
    c = srv.get_db()
    for q in ("UPDATE ra_strings SET text='x'", 'UPDATE ra_strings SET filters=1', 'DELETE FROM ra_strings'):
        with pytest.raises(sqlite3.DatabaseError):
            c.execute(q)
        c.rollback()
    c.close()
    fix = ok(cl(srv).post('/api/ra/strings', json={'replaces': s['id'], 'text': 'corrected AND text'}))['string']
    assert fix['number'] == 'LVS-002' and fix['replaces'] == 'LVS-001' and fix['mandate_id'] == J1
    one = ok(cl(srv).get('/api/ra/strings/%d' % s['id']))
    assert one['string']['text'] == 'better AND text' and [x['event'] for x in one['changes']] == ['created', 'edited', 'approved']
    assert 'LV switchgear' in one['changes'][1]['detail']                         # the wording before the edit


def test_approval_needs_a_clear_yes(srv):
    s = draft(srv); u = '/api/ra/strings/%d/approve' % s['id']; c = cl(srv)
    for body in ({}, {'confirmed': 'yes'}, {'confirmed': True, 'via': 'claude'}, {'confirmed': True, 'via': 'claude', 'user_words': 'haan'},
                 {'confirmed': False, 'via': 'claude', 'user_words': 'haan', 'text': s['text']}):
        assert c.post(u, json=body).status_code == 400, body
    assert c.post(u, json={'confirmed': True, 'via': 'claude', 'user_words': 'haan', 'text': 'something else'}).status_code == 409
    assert c.post('/api/ra/strings/%d/searched' % s['id'], json={}).status_code == 409           # a draft cannot be searched
    a = ok(c.post(u, json={'confirmed': True, 'via': 'claude', 'user_words': 'haan, chala do', 'text': s['text']}))['string']
    assert (a['status'], a['approved_by'], a['approved_via'], a['approved_words']) == ('Approved', 'ra_admin', 'claude', 'haan, chala do')


def test_who_can_see_it(srv):
    s = ready(srv); gid, _ = paste(srv, [A])
    for uid in (RIYA, FREE):
        for p in ('strings', 'families', 'strings/%d' % s['id'], 'mandate/%d' % J1):
            assert cl(srv, uid).get('/api/ra/' + p).status_code == 403, (uid, p)
        assert cl(srv, uid).post('/api/ra/strings', json={'mandate_id': J1, 'text': 'abc', 'family': 'F'}).status_code == 403
        assert cl(srv, uid).post('/api/ra/analyses/%d/link' % gid, json={'string_id': 0}).status_code == 403
    o = cl(srv, OADMIN)
    assert ok(o.get('/api/ra/strings'))['strings'] == [] and ok(o.get('/api/ra/families'))['families'] == []
    for p in ('strings/%d' % s['id'], 'mandate/%d' % J1):
        assert o.get('/api/ra/' + p).status_code in (403, 404)
    assert o.post('/api/ra/analyses/%d/link' % gid, json={'string_id': 0}).status_code == 404
    assert o.post('/api/ra/strings/%d/searched' % s['id'], json={}).status_code in (403, 404)
    assert srv.app.test_client().get('/api/ra/strings').status_code in (302, 401)
    j = json.dumps(cl(srv, RIYA).get('/api/screen-runs/%d' % gid).get_json())
    assert 'LVS-' not in j and 'LV switchgear' not in j


# ── linking screenings ────────────────────────────────────────────────────
def test_two_strings_within_20_minutes_stay_separate(srv):
    s1 = ready(srv); g1, _ = paste(srv, [A, B])
    assert paste(srv, [C])[0] == g1                                              # same string: same analysis
    before = results(srv, s1)
    s2 = ready(srv, 'mccb AND "area sales"'); g2, _ = paste(srv, [B, card('Dev Rao', 'Havells')], verdict='skip')
    assert g2 != g1
    assert results(srv, s1) == before and before['open'] == 3 and before['new'] == 3
    r = results(srv, s2)
    assert (r['cards'], r['skip'], r['new'], r['repeat']) == (2, 2, 1, 1)
    j = ok(cl(srv).get('/api/ra/mandate/%d' % J1))
    st = {s['number']: s for s in j['strings']}
    assert j['active'] == 'LVS-002' and st['LVS-002']['active'] and not st['LVS-001']['active']
    assert st['LVS-001']['status'] == 'Screened' and st['LVS-001']['text'] == s1['text'] and st['LVS-001']['total_results'] == 120


def test_nothing_is_guessed(srv):
    from modules import ra_search
    g0, _ = paste(srv, [A])                                                      # no string at all
    s1 = ready(srv); paste(srv, [B])
    s2 = approve(srv, draft(srv, 'new AND string'))                              # approved, not searched yet
    g, run = paste(srv, [C])
    an = {a['analysis_id']: a['string'] for a in ok(cl(srv).get('/api/ra/mandate/%d' % J1))['analyses']}
    assert an[g0] == '' and an[g] == '' and sorted(set(an.values())) == ['', 'LVS-001']
    with srv.app.test_request_context():
        from flask import session
        session['user_id'] = ADMIN
        c = srv.get_db(); p = ra_search.page_summary(c, J1, [run], 0); c.close()
    assert p['string'] == '' and p['waiting'] == 'LVS-002'
    ok(cl(srv).post('/api/ra/strings/%d/searched' % s1['id'], json={}))          # string 1 is run again: it is active again
    assert ok(cl(srv).get('/api/ra/mandate/%d' % J1))['active'] == 'LVS-001'
    assert s2['status'] == 'Approved'


def test_a_wrong_link_can_be_corrected(srv):
    s1, s2 = ready(srv), ready(srv, 'other AND words')
    g, _ = paste(srv, [A, B])
    link = lambda sid, code=200: cl(srv).post('/api/ra/analyses/%d/link' % g, json={'string_id': sid})
    assert results(srv, s2)['people'] == 2
    ok(link(s1['id']))
    assert results(srv, s1)['people'] == 2 and results(srv, s2)['people'] == 0
    st = {s['number']: s['status'] for s in ok(cl(srv).get('/api/ra/strings'))['strings']}
    assert st == {'LVS-001': 'Screened', 'LVS-002': 'Searched'}
    ok(link(0))
    assert results(srv, s1)['people'] == 0
    assert link(draft(srv, 'a AND b')['id']).status_code == 409                   # a draft
    assert link(ready(srv, 'j2 AND x', J2)['id']).status_code == 400              # another job


def test_batches_sent_together_are_one_analysis(srv):
    ready(srv)
    got, start = [], threading.Barrier(5)

    def go(i):
        start.wait()
        got.append(paste(srv, [card('Person Number%s' % chr(97 + i), 'Firm %s Works' % chr(97 + i))])[0])
    ts = [threading.Thread(target=go, args=(i,)) for i in range(5)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(got) == 5 and len(set(got)) == 1 and got[0]


# ── people ────────────────────────────────────────────────────────────────
def test_the_same_page_twice(srv):
    s = ready(srv)
    _, r1 = paste(srv, [A, B, A])
    from modules import ra_people
    c = srv.get_db()
    one = ra_people.count(c, CO, 'run_id', [r1])
    assert (one['cards'], one['people'], one['new'], one['repeat']) == (3, 2, 2, 0)     # two cards of one person count once
    _, r2 = paste(srv, [A, B, A])
    two = ra_people.count(c, CO, 'run_id', [r2])
    c.close()
    assert (two['people'], two['new'], two['repeat']) == (2, 0, 2)
    r = results(srv, s)
    assert (r['cards'], r['people'], r['open'], r['new']) == (6, 2, 2, 2)


def test_who_is_the_same_person(srv):
    from modules import ra_people
    paste(srv, [card('Rahul Sharma', 'ABB India Pvt Ltd', '6y 0m', 'Pune')])
    c = srv.get_db()

    def kind(text, mid=J1):
        _, run = paste(srv, [text], mid)
        r = ra_people.count(c, CO, 'run_id', [run])
        return [k for k in ('new', 'repeat', 'possible') if r[k]][0], r['seen_on_another_job']
    assert kind(card('Rahul Kumar Sharma', 'ABB', '6y 2m', 'Mumbai')) == ('repeat', 0)     # experience fits
    assert kind(card('Rahul Sharma', 'ABB', '6y 1m', 'Pune'), J2) == ('repeat', 1)
    assert kind(card('Rahul Sharma', 'ABB', '15y 0m', 'Pune')) == ('possible', 0)          # same city, but 9 more years
    assert kind(card('Rahul Sharma', 'Siemens', '6y 0m', 'Pune')) == ('possible', 0)       # other company: never merged
    assert kind(card('Rahul Verma', 'ABB', '6y 0m', 'Pune')) == ('new', 0)                 # one shared word is not a match
    assert kind(card('Rahul', 'ABB', '6y 0m', 'Pune')) == ('new', 0)
    c.close()


def test_no_phone_or_email_is_kept(srv):
    paste(srv, [card('Asha Verma 9811122334', 'ABB asha@example.com', extra='Call 98111 22334 or asha@example.com')])
    c = srv.get_db()
    t = json.dumps([[str(v) for v in r] for r in c.execute('SELECT * FROM ra_people')] + [r[0] for r in c.execute('SELECT word FROM ra_people_words')])
    c.close()
    assert 'Asha' in t and '@' not in t and '98111' not in t


def test_old_screenings_are_loaded_once(srv):
    from modules import ra_people
    paste(srv, [A, B]); paste(srv, [A, C])
    c = srv.get_db()
    want = ra_people.count(c, CO, 'string_id', 0)
    for t in ('ra_people', 'ra_people_words', 'ra_sightings', 'ra_runs_done'):     # as on the day of the deploy
        c.execute('DELETE FROM ' + t)
    c.commit()
    assert ok(cl(srv).get('/api/ra/mandate/%d' % J1))['loading'] is True
    new_first = paste(srv, [B])[1]                                                # a live page before the old ones are loaded
    while ra_people.load_some(1):
        pass
    assert ra_people.load_some() == 0 and rowcount(srv, 'ra_sightings') == 5
    r = ra_people.count(c, CO, 'run_id', [new_first])
    c.close()
    assert want['people'] == 3 and rowcount(srv, 'ra_people') == 3
    assert (r['new'], r['repeat']) == (0, 1)                                       # right although it was saved first
    assert ok(cl(srv).get('/api/ra/mandate/%d' % J1))['loading'] is False


def test_history_trouble_never_breaks_a_screening(srv, monkeypatch):
    from modules import ra_people
    ready(srv)
    with monkeypatch.context() as mp:
        mp.setattr(ra_people, '_put', lambda *a: 1 / 0)
        gid, run = paste(srv, [A])
    assert gid and run and rowcount(srv, 'ra_sightings') == 0                      # cards kept, people not yet
    ra_people.load_some()
    assert rowcount(srv, 'ra_sightings') == 1                                      # picked up later


def test_reading_stays_on_the_indexes(srv):
    c = srv.get_db()
    plan = lambda q, a=(): ' '.join(r['detail'] for r in c.execute('EXPLAIN QUERY PLAN ' + q, a))
    assert 'SCAN r USING COVERING INDEX' in plan('SELECT r.id FROM ext_screen_runs r INDEXED BY idx_ext_screen_runs_list WHERE NOT EXISTS '
                                                 '(SELECT 1 FROM ra_runs_done d WHERE d.run_id=r.id) ORDER BY r.id LIMIT 5')
    assert 'COVERING INDEX' in plan('SELECT group_id FROM ext_screen_runs WHERE company_id=1 AND mandate_id=1 AND string_id=1 GROUP BY group_id ORDER BY group_id DESC LIMIT 5')
    c.close()


# ── the connector tools and the screen page ───────────────────────────────
def test_connector_tools(srv, monkeypatch):
    import mcp_server as mcp

    class Ats:                                          # the same calls as modules/mcp_connector.py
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

    def call(name, **args):
        r = mcp._handle_rpc({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': name, 'arguments': args}})['result']
        t = r['content'][0]['text']
        return t if r.get('isError') else json.loads(t)
    s = call('ra_create_string', mandate_id=J1, family='LV Sales', text='mcb AND sales', angle='Products')['string']
    assert s['number'] == 'LVS-001' and s['status'] == 'Draft' and s['created_via'] == 'claude'
    assert 'must say yes' in call('ra_approve_string', string_id=s['id'], text=s['text'], user_words='', confirmed=True)
    assert 'must say yes' in call('ra_approve_string', string_id=s['id'], text=s['text'], user_words='haan', confirmed='true')
    ats.uid = RIYA                                      # a recruiter's connector has the recruiter's limits
    assert '403' in call('ra_search_history') and '403' in call('ra_approve_string', string_id=s['id'], text=s['text'], user_words='haan', confirmed=True)
    ats.uid = ADMIN
    assert call('ra_approve_string', string_id=s['id'], text=s['text'], user_words='haan', confirmed=True)['string']['approved_words'] == 'haan'
    assert call('ra_mark_searched', string_id=s['id'], total_results=412)['string']['total_results'] == 412
    paste(srv, [A, B])
    assert call('ra_search_history', family='LVS')['strings'][0]['results']['open'] == 2
    assert len(call('ra_string_results', string_id=s['id'])['analyses']) == 1
    monkeypatch.setattr(mcp, 'ALLOW_WRITES', False)     # the existing write switch
    names = {t['name'] for t in mcp._handle_rpc({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})['result']['tools']}
    assert 'ra_search_history' in names and not {'ra_create_string', 'ra_approve_string', 'ra_mark_searched'} & names
    assert 'disabled' in call('ra_approve_string', string_id=s['id'], text='x', user_words='x', confirmed=True)


def test_screen_page_shows_the_history_to_admins_only(srv, monkeypatch):
    from modules import naukri_screen as ns, screen_page as sp
    ready(srv)
    monkeypatch.setattr(sp, 'ns_split', lambda core, text: {'profiles': [{'key': str(i), 'name': t.split('\n')[0], 'text': t} for i, t in enumerate((A, B))]})
    monkeypatch.setattr(ns, '_deepseek_key', lambda core: 'k')
    monkeypatch.setattr(ns, '_screen_chunks', lambda core, key, system, chunks, facts: [
        ({'results': [{'key': c['key'], 'verdict': 'open', 'score': 80, 'reason': 'ok'} for c in ch]}, None) for ch in chunks])

    def run(uid):
        import time
        c = cl(srv, uid)
        jid = c.post('/api/screen-page', json={'mandate_id': J1, 'page_text': 'x' * 100}).get_json()['job_id']
        for _ in range(100):
            j = c.get('/api/screen-page/' + jid).get_json()
            if j['status'] != 'running':
                return j
            time.sleep(0.05)
    j = run(ADMIN)
    assert j['status'] == 'done' and j['history']['string'] == 'LVS-001' and j['history']['new'] == 2, j
    assert run(ADMIN)['history']['repeat'] == 2
    j = run(RIYA)
    assert j['status'] == 'done' and j['history'] is None and 'LVS' not in json.dumps(j)
    from modules import screen_runs
    monkeypatch.setattr(screen_runs, '_keep_prompt', lambda *a: 1 / 0)               # history cannot be saved
    j = run(ADMIN)
    assert j['status'] == 'done' and len(j['rows']) == 2 and any('could not be saved' in w for w in j['warnings'])
