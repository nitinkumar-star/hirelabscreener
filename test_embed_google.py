"""
Google profile AI (modules/embed_google.py). Made-up people only; Google is never called.
Run:   pytest test_embed_google.py -q
"""
import json

import pytest
import requests

from test_mail_light import srv, client, CO, CO_B, ADMIN, RIYA  # noqa: F401  (fixture)

URL = '/api/admin/google-ai'
J1, J2, JB, OWNER, BASE = 994201, 994202, 994203, 994299, 994300
KEY = 'made-up-gemini-key'


class Web:
    """Stands in for Google and for the old provider."""
    def __init__(self):
        self.google, self.old, self.fail = [], [], None

    def post(self, url, headers=None, json=None, timeout=None, **kw):
        r = requests.Response()
        if 'googleapis' not in url:
            self.old.append(url)
            r.status_code, r._content = 402, b'{"detail":"Insufficient account balance"}'
            return r
        assert url.endswith('gemini-embedding-2:embedContent') and headers['x-goog-api-key'] == KEY
        if self.fail:
            r.status_code, r._content = self.fail
            return r
        t = json['content']['parts'][0]['text']
        self.google.append(t)
        v = [0.01] * 768
        v[0 if 'witchgear' in t else 1] = 1.0
        r.status_code, r._content = 200, __import__('json').dumps(
            {'embedding': {'values': v}, 'usageMetadata': {'promptTokenCount': 1000}}).encode()
        return r


@pytest.fixture
def w(srv, monkeypatch):
    from modules import embed_google as eg, embed_guard
    web = Web()
    monkeypatch.setattr(requests, 'post', web.post)
    monkeypatch.setattr(eg, 'GAP', 0)
    monkeypatch.setattr(eg, 'SETTLE', 0)
    real = srv._get_setting_raw
    monkeypatch.setattr(srv, '_get_setting_raw', lambda k, d='': {'gemini_api_key': KEY, 'embedding_api_key': 'oldkey'}.get(k) or real(k, d))
    embed_guard._blocked.clear()

    def clean():
        c = srv.get_db()
        ids = (J1, J2, JB)
        # this company holds only the rows of this test
        for t, col in (('candidates', 'id'), ('embedding_jobs', 'candidate_id')):
            c.execute('DELETE FROM %s WHERE %s BETWEEN ? AND ?' % (t, col), (BASE, BASE + 90))
        c.execute('DELETE FROM mandates WHERE id IN (?,?,?)', ids)
        c.execute('DELETE FROM mandate_vectors WHERE mandate_id IN (?,?,?)', ids)
        c.execute('DELETE FROM embed_switch'); c.execute('DELETE FROM embed_slots')
        c.execute('DELETE FROM users WHERE id=?', (OWNER,))
        c.commit(); c.close()
    clean()
    c = srv.get_db()
    c.execute("INSERT INTO users (id,username,password_hash,display_name,role,company_id) VALUES (?,?,?,?,?,?)", (OWNER, 'gowner', 'x', 'Owner', 'admin', CO))
    for mid, co, role in ((J1, CO, 'LV Sales Manager'), (J2, CO, 'Plant Manager'), (JB, CO_B, 'Sales Head')):
        c.execute("INSERT INTO mandates (id,owner_id,role,client,status,jd) VALUES (?,?,?,'Acme Panels','active',?)",
                  (mid, co, role, 'Sell LV switchgear for Acme Panels. Call 9000000001' if mid != J2 else 'Run the plant and its people'))
        c.execute("INSERT INTO mandate_vectors (mandate_id,embedding_vec,status,embedding_model,embedding_text_version) VALUES (?,?,'completed','jina-embeddings-v3',?)",
                  (mid, srv._vec_to_blob([1.0, 0.0, 0.0]), srv.JD_TEXT_TEMPLATE))
    c.commit(); c.close()
    person(srv, 1, 'Asha Verma', 'sells switchgear, asha.verma@example.com +91 90000 00001', vec=[0.6, 0.8, 0.0])
    person(srv, 2, 'Vikram Rao', 'runs the assembly plant', vec=[0.0, 1.0, 0.0])
    person(srv, 3, 'Omkar Nair', 'sells switchgear in Pune')                    # never had a score
    person(srv, 9, 'Other Agency', 'sells switchgear', co=CO_B, mid=JB, vec=[1.0, 0.0, 0.0])
    yield web
    clean()


def person(srv, n, name, does, co=CO, mid=J1, vec=None):
    c = srv.get_db()
    c.execute('INSERT INTO candidates (id,owner_id,mandate_id,name,designation,career_summary,embedding,embedding_vec,embedding_text,embedding_model,'
              "embedding_text_version,embedding_status) VALUES (?,?,?,?,'Manager',?,?,?,?,?,?,?)",
              (BASE + n, co, mid, name, does, json.dumps(vec) if vec else '', srv._vec_to_blob(vec) if vec else None,
               '%s\nCurrent Role: Manager\nResume:\n%s %s' % (name, name, does) if vec else '', 'jina-embeddings-v3' if vec else '',
               srv.EMBED_TEXT_TEMPLATE if vec else '', 'completed' if vec else 'pending'))
    c.commit(); c.close()


def q(srv, sql, *a):
    c = srv.get_db()
    try:
        out = [tuple(r) for r in c.execute(sql, a)]
        c.commit()
        return out
    finally:
        c.close()


def live(srv, co=CO):
    return (q(srv, 'SELECT id, embedding_vec, embedding_model FROM candidates WHERE owner_id=? AND id BETWEEN ? AND ? ORDER BY id', co, BASE, BASE + 90),
            q(srv, 'SELECT mandate_id, embedding_vec, embedding_model FROM mandate_vectors WHERE mandate_id IN (?,?,?) ORDER BY mandate_id', J1, J2, JB))


def do(srv, what, code=200):
    """Press the button and do the background work."""
    from modules import embed_google as eg
    r = client(srv, OWNER).post(URL, json={'do': what})
    assert r.status_code == code, r.get_json()
    if code == 200:
        eg.run(CO)
    return client(srv, OWNER).get(URL).get_json()


def rank(srv, vec):
    c = srv.get_db()
    try:
        with srv.app.test_request_context(), srv.tenant_pin(CO):
            return {i: s for s, i in srv._search_rank(c, vec, -9, 9999, 9999, CO)[0] if BASE <= i <= BASE + 90}
    finally:
        c.close()


def test_only_the_main_admin(srv, w):
    for uid in (ADMIN, RIYA):
        c = client(srv, uid)
        assert c.get(URL).status_code == c.post(URL, json={'do': 'build'}).status_code == c.get('/admin/google-ai').status_code == 403
    assert srv.app.test_client().post(URL, json={'do': 'build'}).status_code == 401
    assert client(srv, OWNER).get('/admin/google-ai').status_code == 200
    assert client(srv, OWNER).post(URL, json={'do': 'x'}).status_code == 400
    assert not w.google


def test_build_changes_nothing_in_matching_and_hides_private_details(srv, w):
    before = live(srv)
    do(srv, 'google', 400)                                   # not before everybody is read
    d = do(srv, 'build')
    assert d['job'] == '' and not d['error'] and d['left'] == 0 and d['jobs_left'] == 0 and d['can_switch'] and d['provider'] == 'old'
    assert live(srv) == before
    assert d['tokens'] == 1000 * len(w.google) and d['usd'] > 0
    sent = '\n'.join(w.google)
    for private in ('Asha', 'Verma', '90000', '9000000001', 'example.com', 'Acme', 'Omkar'):
        assert private not in sent
    assert sum(t.startswith('task: search result | query: ') for t in w.google) == q(srv, 'SELECT COUNT(*) FROM mandates WHERE owner_id=?', CO)[0][0]
    assert not q(srv, 'SELECT 1 FROM embed_slots WHERE company_id<>?', CO)
    n = len(w.google)
    do(srv, 'build')
    assert len(w.google) == n                                # nobody is paid twice


def test_switch_and_back_keep_every_score(srv, w):
    before = live(srv)
    do(srv, 'build')
    d = do(srv, 'google')
    assert d['provider'] == 'google' and d['job'] == '' and d['old_saved'] == q(
        srv, "SELECT COUNT(*) FROM embed_slots WHERE provider='old' AND kind='person'")[0][0] >= 2
    people, jobs = live(srv)
    assert [(i, len(v) // 4, m) for i, v, m in people] == [(BASE + n, 768, 'gemini-embedding-2') for n in (1, 2, 3)]
    assert [len(v) // 4 for _i, v, _m in jobs] == [768, 768, 3]                     # the other company is untouched
    assert live(srv, CO_B)[0][0][2] == 'jina-embeddings-v3'
    assert 'sells switchgear in Pune' in q(srv, 'SELECT embedding_text FROM candidates WHERE id=?', BASE + 3)[0][0]
    # settings follow the company
    with srv.app.test_request_context():
        with srv.tenant_pin(CO):
            assert srv.get_setting('embedding_model') == 'gemini-embedding-2' and srv.get_setting('embedding_api_key') == KEY
        with srv.tenant_pin(CO_B):
            assert srv.get_setting('embedding_model') != 'gemini-embedding-2' and srv.get_setting('embedding_api_key') == 'oldkey'
    r = client(srv, OWNER).get('/api/match/mandate/%d/candidates' % J1)
    assert r.status_code == 200
    n = len(w.google)
    d = do(srv, 'old')
    assert d['provider'] == 'old' and d['job'] == ''
    after = live(srv)
    assert after[1] == before[1] and after[0][:2] == before[0][:2] and after[0][2][1] is None
    assert srv.get_setting('embedding_model') != 'gemini-embedding-2'
    d = do(srv, 'google')                                    # and forward again without paying
    assert d['provider'] == 'google' and len(w.google) == n and live(srv)[0] == people and live(srv)[1] == jobs


def test_new_person_and_changed_jd_after_the_switch(srv, w):
    do(srv, 'build')
    person(srv, 4, 'Late Comer', 'sells switchgear in Delhi')
    q(srv, "UPDATE mandates SET jd='Sell switchgear and busducts now' WHERE id=?", J1)
    do(srv, 'google')
    assert q(srv, 'SELECT embedding_vec, embedding_status, embedding FROM candidates WHERE id=?', BASE + 4) == [(None, 'pending', '')]
    assert q(srv, 'SELECT embedding_vec FROM mandate_vectors WHERE mandate_id=?', J1) == [(None,)]
    c = srv.get_db()
    srv._backfill_mandate_jd(c, 500, '')
    srv.queue_embedding_job(BASE + 4, c)
    job = c.execute('SELECT * FROM embedding_jobs WHERE candidate_id=? ORDER BY id DESC', (BASE + 4,)).fetchone()
    with srv.tenant_pin(CO):
        assert srv._process_job(c, job, '') == 'completed'
    c.close()
    assert 'Late' not in w.google[-1] and any('busducts' in t and t.startswith('task: search result') for t in w.google)
    v, m, e = q(srv, 'SELECT embedding_vec, embedding_model, embedding FROM candidates WHERE id=?', BASE + 4)[0]
    assert len(v) == 768 * 4 and m == 'gemini-embedding-2' and len(e) < 10
    assert len(q(srv, 'SELECT embedding_vec FROM mandate_vectors WHERE mandate_id=?', J1)[0][0]) == 768 * 4


def test_waiting_jobs_of_the_old_account_are_dropped(srv, w):
    do(srv, 'build')
    for n, at in ((3, '2020-01-01T00:00:00'), (1, '2099-01-01T00:00:00')):          # 1 was changed after Google read it
        q(srv, "INSERT INTO embedding_jobs (candidate_id,status,created_at) VALUES (?,'retrying',?)", BASE + n, at)
    do(srv, 'google')
    assert q(srv, 'SELECT candidate_id, status FROM embedding_jobs WHERE candidate_id BETWEEN ? AND ? ORDER BY 1', BASE, BASE + 90) == [
        (BASE + 1, 'pending'), (BASE + 3, 'cancelled')]


def test_a_call_that_crosses_the_switch_is_not_stored(srv, w, monkeypatch):
    models = iter(['jina-embeddings-v3', 'gemini-embedding-2'])
    monkeypatch.setattr(srv, '_embed_model', lambda: next(models, 'gemini-embedding-2'))
    monkeypatch.setattr(srv, 'embed_one', lambda t: [0.5] * 3)
    c = srv.get_db()
    r = srv.embed_candidate_row(c, c.execute('SELECT * FROM candidates WHERE id=?', (BASE + 3,)).fetchone(), '')
    c.close()
    assert r['status'] == 'failed' and srv._is_retryable_embed_error(r['error'])
    assert q(srv, 'SELECT embedding_vec FROM candidates WHERE id=?', BASE + 3) == [(None,)]


def test_an_interrupted_switch_can_go_on(srv, w, monkeypatch):
    from modules import embed_google as eg
    before = live(srv)
    do(srv, 'build')
    real = eg._swap_people
    monkeypatch.setattr(eg, '_swap_people', lambda *a: 1 / 0)
    d = do(srv, 'google')
    assert 'Press the button again' in d['error'] and d['job'] == ''
    monkeypatch.setattr(eg, '_swap_people', real)
    d = do(srv, 'google')                                                     # go on
    assert not d['error'] and {m for _i, _v, m in live(srv)[0]} == {'gemini-embedding-2'}
    do(srv, 'old')
    assert live(srv)[1] == before[1] and live(srv)[0][:2] == before[0][:2]


def test_no_balance_stops_the_build_and_later_pauses_the_queue(srv, w):
    w.fail = (429, b'{"error":{"message":"Your prepayment credits are depleted."}}')
    d = do(srv, 'build')
    assert d['job'] == '' and 'depleted' in d['error'] and not d['can_switch'] and d['provider'] == 'old'
    w.fail = (403, b'{"error":{"message":"Key %s not allowed"}}' % KEY.encode())
    d = do(srv, 'build')
    assert 'did not accept' in d['error'] and KEY not in d['error']
    w.fail = None
    assert not do(srv, 'build')['error']
    do(srv, 'google')
    w.fail = (429, b'{"error":{"message":"Your prepayment credits are depleted."}}')
    with srv.app.test_request_context(), srv.tenant_pin(CO):
        assert 'error' in srv.embed_one('some switchgear text', 'query')
        assert srv._embed_guard.paused(srv._embed_account())
        assert 'Google balance is finished' in srv._embed_guard.off_message(srv._LAST_EMBED_ERROR, srv.get_setting('embedding_base_url'))
        n = len(w.google)
        w.fail = None
        assert 'error' in srv.embed_one('again') and len(w.google) == n     # not called again while it is paused
    assert not w.old


def test_a_refused_text_does_not_stop_the_rest(srv, w):
    w.fail = (400, b'{"error":{"message":"bad text"}}')
    d = do(srv, 'build')
    assert not d['error'] and d['left'] == 0
    do(srv, 'google')
    assert q(srv, 'SELECT embedding, embedding_status FROM candidates WHERE id=?', BASE + 1) == [('[]', 'missing')]


def test_scores_keep_the_old_scale(srv, w):
    from modules import embed_google as eg
    import random
    np = srv._np
    rnd = random.Random(1)
    jd_o, jd_g = q(srv, 'SELECT embedding_vec FROM mandate_vectors WHERE mandate_id=?', J1)[0][0], [1.0] + [0.0] * 767
    for n in range(20, 80):
        x = rnd.uniform(0.3, 0.9)
        person(srv, n, 'P %d' % n, 'x', vec=[x, (1 - x * x) ** .5, 0.0])
        g = 0.5 + 0.2 * x                                    # Google: same order, narrower and elsewhere
        q(srv, "INSERT INTO embed_slots (company_id,provider,kind,ref_id,vec) VALUES (?,'google','person',?,?)", CO, BASE + n,
          srv._vec_to_blob([g, (1 - g * g) ** .5] + [0.0] * 766))
    q(srv, "INSERT INTO embed_slots (company_id,provider,kind,ref_id,vec) VALUES (?,'google','job',?,?)", CO, J1, srv._vec_to_blob(jd_g))
    c = srv.get_db()
    gain, shift = eg.fit(srv, c, CO)
    c.close()
    assert gain == pytest.approx(5, abs=.01) and shift == pytest.approx(-2.5, abs=.02)
    old = rank(srv, list(np.frombuffer(jd_o, dtype=np.float32)))
    q(srv, "UPDATE candidates SET embedding_vec=(SELECT vec FROM embed_slots WHERE kind='person' AND ref_id=candidates.id) WHERE id BETWEEN ? AND ?", BASE + 20, BASE + 79)
    q(srv, "INSERT INTO embed_switch (company_id,provider,gain,shift) VALUES (?,'google',?,?)", CO, gain, shift)
    new = rank(srv, jd_g)
    assert all(new[BASE + n] == pytest.approx(old[BASE + n], abs=.02) for n in range(20, 80))
    assert eg.scale(CO_B) == (1.0, 0.0)


def test_knowledge_base_and_trial_are_closed_on_google(srv, w):
    do(srv, 'build'); do(srv, 'google')
    c = client(srv, OWNER)
    n = len(w.google)
    assert c.post('/api/vector/reindex', json={}).status_code == 400
    assert c.post('/api/vector/config', json={'embedding_model': 'x'}).status_code == 409
    assert c.get('/admin/google-trial').headers['Location'].endswith('/admin/google-ai')
    assert c.post('/api/admin/google-trial/start', json={'jobs': [J1, J2]}).status_code == 400
    assert len(w.google) == n
