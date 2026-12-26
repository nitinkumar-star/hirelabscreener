"""
Google AI trial (modules/embed_trial.py). Made-up people only; Google is never called.
Run:   pytest test_embed_trial.py -q
"""
import json

import pytest
import requests

from test_mail_light import srv, client, CO, CO_B, ADMIN, ADMIN_B, RIYA  # noqa: F401  (fixture)

URL = '/api/admin/google-trial'
J1, J2, JB = 995201, 995202, 995203
BASE = 995300
OWNER = 995299
KEY = 'made-up-gemini-key'


class Google:
    def __init__(self):
        self.sent, self.fail = [], None

    def post(self, url, headers=None, json=None, timeout=None, **kw):
        assert url.startswith('https://generativelanguage.googleapis.com/') and url.endswith('gemini-embedding-2:embedContent')
        assert KEY not in url and headers['x-goog-api-key'] == KEY
        assert json['embedContentConfig'] == {'outputDimensionality': 768}
        text = json['content']['parts'][0]['text']
        r = requests.Response()
        if self.fail:
            r.status_code, r._content = self.fail
            return r
        self.sent.append(text)
        good = 'switchgear' in text.lower()
        r.status_code = 200
        r._content = __import__('json').dumps({'embedding': {'values': [1.0, 0.1 if good else 3.0] + [0.0] * 766},
                                               'usageMetadata': {'promptTokenCount': 100}}).encode()
        return r


@pytest.fixture
def g(srv, monkeypatch):
    fake = Google()
    monkeypatch.setattr(requests, 'post', fake.post)
    real = srv.get_setting
    monkeypatch.setattr(srv, 'get_setting', lambda k, d='': KEY if k == 'gemini_api_key' else real(k, d))
    c = srv.get_db()
    ids = (J1, J2, JB)
    c.execute('DELETE FROM candidates WHERE id BETWEEN ? AND ?', (BASE, BASE + 90))
    c.execute('DELETE FROM mandates WHERE id IN (?,?,?)', ids)
    c.execute('DELETE FROM mandate_vectors WHERE mandate_id IN (?,?,?)', ids)
    c.execute('DELETE FROM embed_trials'); c.execute('DELETE FROM embed_trial_vecs')
    c.execute("INSERT OR IGNORE INTO users (id,username,password_hash,display_name,role,company_id) VALUES (?,?,?,?,?,?)",
              (OWNER, 'trialowner', 'x', 'Owner', 'admin', CO))
    old = srv._vec_to_blob([1.0, 0.0, 0.0])
    for mid, co, role, cl in ((J1, CO, 'LV Sales Manager', 'Acme Panels'), (J2, CO, 'Production Manager', 'Zed Works'), (JB, CO_B, 'Sales Head', 'Other')):
        c.execute("INSERT INTO mandates (id,owner_id,role,client,status,jd) VALUES (?,?,?,?,'active',?)",
                  (mid, co, role, cl, 'Sell LV switchgear for Acme Panels. Call 9000000001' if mid == J1 else 'Run the plant'))
        c.execute("INSERT INTO mandate_vectors (mandate_id,embedding_vec,status) VALUES (?,?,'completed')", (mid, old))

    def one(n, name, title, stage, mid=J1, co=CO, vec=(1.0, 0.0, 0.0), text=None):
        t = '%s\nCurrent Role: %s\nResume:\n%s sells switchgear' % (name, title, name) if text is None else text
        c.execute('INSERT INTO candidates (id,owner_id,mandate_id,name,designation,stage,phone,embedding_vec,embedding_text) VALUES (?,?,?,?,?,?,?,?,?)',
                  (BASE + n, co, mid, name, title, stage, '90000%05d' % n, srv._vec_to_blob(vec) if vec else None, t if vec else ''))
    one(1, 'Asha Verma', 'Sales Manager', 'Shared with Client', vec=(0.2, 1.0, 0.0),
        text="Asha Verma\nCurrent Role: Sales Manager\nResume:\nASHA VERMA asha.verma@example.com +91 90000 00001 linkedin.com/in/ashav "
             "Date of Birth: 12 March 1990 Father's Name: Mr Mohan Verma sells switchgear since 2012")
    one(2, 'Vikram Rao', 'Area Sales Manager', 'Interested', vec=(0.3, 1.0, 0.0))
    one(3, 'Kiran Shah', 'Sales Manager', 'Not Suitable', text='Kiran Shah\nCurrent Role: Sales Manager\nsolar cables only here')
    one(4, 'Neha Joshi', 'Sales Manager', 'Not Interested')
    one(5, 'Omkar Nair', 'Sales Manager', 'Central DB', mid=J2, vec=None)
    one(6, 'Ravi Menon', 'Production Manager', 'Called', mid=J2, text='Ravi Menon\nCurrent Role: Production Manager\nruns the assembly plant')
    one(9, 'Other Agency', 'Sales Manager', 'Interested', mid=JB, co=CO_B)
    c.commit(); c.close()
    yield fake
    c = srv.get_db()
    c.execute('DELETE FROM candidates WHERE id BETWEEN ? AND ?', (BASE, BASE + 90))
    c.execute('DELETE FROM mandates WHERE id IN (?,?,?)', ids)
    c.execute('DELETE FROM mandate_vectors WHERE mandate_id IN (?,?,?)', ids)
    c.execute('DELETE FROM embed_trials'); c.execute('DELETE FROM embed_trial_vecs'); c.execute('DELETE FROM users WHERE id=?', (OWNER,))
    c.commit(); c.close()


def finish(c, jobs=(J1, J2)):
    t = c.post(URL + '/start', json={'jobs': list(jobs)}).get_json()['trial']
    for _ in range(40):
        if not t['left']:
            return t
        t = c.post(URL + '/step', json={'trial': t['id']}).get_json()['trial']
    raise AssertionError('never finished')


def snapshot(srv):
    c = srv.get_db()
    out = [[tuple(r) for r in c.execute(q)] for q in (
        'SELECT id, stage, mandate_id, embedding_vec, embedding_text, updated_at FROM candidates ORDER BY id',
        'SELECT mandate_id, embedding_vec, status, embedding_model FROM mandate_vectors ORDER BY mandate_id',
        'SELECT key, value FROM settings ORDER BY key', 'SELECT COUNT(*) FROM match_feedback')]
    c.close()
    return out


def test_only_the_main_admin(srv, g):
    for uid, code in ((ADMIN, 403), (RIYA, 403), (None, 401)):
        c = client(srv, uid) if uid else srv.app.test_client()
        assert c.get(URL).status_code == code
        for p in ('/start', '/step', '/verdict'):
            assert c.post(URL + p, json={'jobs': [J1, J2], 'trial': 1}).status_code == code
        assert c.get('/admin/google-trial').status_code == (403 if uid else 302)
    assert client(srv, OWNER).get('/admin/google-trial').status_code == 200
    assert not g.sent


def test_trial_ranks_both_and_changes_nothing_else(srv, g):
    before = snapshot(srv)
    c = client(srv, OWNER)
    t = finish(c)
    assert snapshot(srv) == before
    j = next(x for x in t['jobs'] if x['id'] == J1)
    assert (j['good'], j['bad']) == (2, 1)
    assert j['old_right'] == 0 and j['google_right'] == 100       # the made-up old AI had it upside down
    assert {p['id'] for p in j['old_order']} == {p['id'] for p in j['google_order']}
    assert [p['id'] for p in j['new']] == [BASE + 5] and j['new'][0]['group'] == 'new'
    assert t['tokens'] == 100 * len(g.sent) == 100 * t['total']
    assert t['usd'] == pytest.approx(t['tokens'] * 0.2 / 1e6, abs=1e-4) and t['all_usd'] is not None
    con = srv.get_db()
    r = con.execute("SELECT SUM(input_tokens) t, SUM(cost_usd) c FROM api_usage WHERE endpoint='google_trial'").fetchone()
    con.close()
    assert r['t'] >= t['tokens'] and r['c'] == pytest.approx(r['t'] * 0.2 / 1e6)
    assert BASE + 9 not in {p['id'] for x in t['jobs'] for p in x['google_order'] + x['new']}


def test_no_private_details_are_sent(srv, g):
    finish(client(srv, OWNER))
    every = '\n'.join(g.sent).lower()
    for x in ('asha', 'verma', 'mohan', 'omkar', 'example.com', '90000', 'linkedin', '1990', 'acme'):
        assert x not in every, x
    assert 'sells switchgear since 2012' in every
    assert sum(s.startswith('task: search result | query: ') for s in g.sent) == 2
    assert all(s.startswith(('task: search result | query: ', 'title: none | text: ')) for s in g.sent)


def test_an_error_stops_and_can_continue_and_nothing_is_paid_twice(srv, g):
    c = client(srv, OWNER)
    t = c.post(URL + '/start', json={'jobs': [J1, J2]}).get_json()['trial']
    assert not g.sent                                             # start alone sends nothing
    g.fail = (429, json.dumps({'error': {'message': 'quota ' + KEY}}).encode())
    r = c.post(URL + '/step', json={'trial': t['id']})
    assert r.status_code == 502 and 'balance' in r.get_json()['error'] and KEY not in r.get_data(as_text=True)
    assert c.get(URL).get_json()['trial']['left'] == t['total']
    g.fail = None
    while t['left']:
        t = c.post(URL + '/step', json={'trial': t['id']}).get_json()['trial']
    n = len(g.sent)
    again = finish(c)
    assert len(g.sent) == n and again['tokens'] == 0


def test_wrong_input_and_other_company(srv, g):
    c = client(srv, OWNER)
    for jobs in (None, [J1], [J1, J1], [J1, JB], ['x', J1], [J1, J2, J1]):
        assert c.post(URL + '/start', json={'jobs': jobs}).status_code == 400
    assert c.post(URL + '/step', json={'trial': 'x'}).status_code == 404
    t = finish(c)
    assert c.post(URL + '/verdict', json={'trial': t['id'], 'job': J1, 'verdict': 'google'}).status_code == 200
    assert c.post(URL + '/verdict', json={'trial': t['id'], 'job': J1, 'verdict': 'x'}).status_code == 400
    assert c.post(URL + '/verdict', json={'trial': t['id'], 'job': JB, 'verdict': 'old'}).status_code == 404
    assert [j['verdict'] for j in c.get(URL).get_json()['trial']['jobs']] == ['google', '']


def test_choose_takes_at_most_25_different_people_a_job(srv, g):
    from modules import embed_trial as et
    con = srv.get_db()
    for n in range(20, 80):
        con.execute("INSERT INTO candidates (id,owner_id,mandate_id,name,designation,stage,embedding_vec) VALUES (?,?,?,?,'Sales Manager',?,?)",
                    (BASE + n, CO, J1, 'P%d' % n, 'Interested' if n < 45 else 'Not Suitable', srv._vec_to_blob([1.0, 0.0, 0.0])))
    got = et.choose(con, CO, [{'id': J1, 'role': 'LV Sales Manager'}, {'id': J2, 'role': 'Production Manager'}])
    con.rollback(); con.close()
    a = [p for p in got if p['job'] == J1]
    assert len(a) <= 25 and len({p['id'] for p in got}) == len(got)
    assert sum(p['group'] == 'good' for p in a) == 10 and sum(p['group'] == 'bad' for p in a) == 8
