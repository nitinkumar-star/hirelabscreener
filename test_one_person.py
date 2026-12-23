"""
One person = one profile + one CV (modules/one_person.py).

Run:   pytest test_one_person.py -q
"""
import io
import os
import sys
import json
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope='module')
def S():
    os.environ['DATA_DIR'] = tempfile.mkdtemp(prefix='onep_')
    import server
    server.app.config['TESTING'] = True
    conn = server.get_db(); c = conn.cursor()

    def company(n):
        c.execute("INSERT INTO companies (name, status, created_at) VALUES (?, 'active', '2026-01-01T00:00:00')", (n,))
        return c.lastrowid

    def user(n, co, admin=1, role='user'):
        c.execute("INSERT INTO users (username, password_hash, display_name, role, status, company_id, is_company_admin, created_at) "
                  "VALUES (?, 'x', ?, ?, 'approved', ?, ?, '2026-01-01T00:00:00')", (n, n, role, co, admin))
        return c.lastrowid

    def job(role, co):
        c.execute("INSERT INTO mandates (client, role, status, owner_id, created_at) VALUES ('Acme', ?, 'active', ?, '2026-10-01')", (role, co))
        return c.lastrowid
    A, B = company('One A'), company('One B')
    ids = dict(A=A, B=B, a=user('one_a', A), b=user('one_b', B), rec=user('one_rec', A, 0), fl=user('one_fl', A, 0, 'freelancer'))
    ids.update(j1=job('Java Lead', A), j2=job('Architect', A), jb=job('PM', B))
    conn.commit(); conn.close()
    server.IDS = ids
    return server


def cl(S, who='a'):
    c = S.app.test_client()
    with c.session_transaction() as s:
        s['user_id'] = S.IDS[who]
    return c


def rows(S, sql, *a):
    conn = S.get_db()
    try:
        return [dict(r) for r in conn.execute(sql, a)]
    finally:
        conn.close()


def cand(S, cid):
    return rows(S, 'SELECT * FROM candidates WHERE id=?', cid)[0]


def push(S, mid, who='a', **f):
    r = cl(S, who).post('/api/extension/push', json=dict({'mandate_id': mid}, **f))
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def cv(S, cid, body, name):
    r = cl(S).post('/api/candidates/%d/cv' % cid, data={'cv': (io.BytesIO(body), name)}, content_type='multipart/form-data')
    assert r.status_code == 200, r.get_json()


def count(S, name):
    return len(rows(S, 'SELECT id FROM candidates WHERE name=?', name))


def test_push_same_job_by_phone_updates_and_blanks_keep(S):
    j = S.IDS['j1']
    a = push(S, j, name='Asha Rao', phone='9811100001', email='asha@x.com', company='TCS', ctc_expected=30, linkedin_url='https://www.linkedin.com/in/asha-rao/')
    conn = S.get_db(); conn.execute("UPDATE candidates SET stage='Interview' WHERE id=?", (a['candidate_id'],)); conn.commit(); conn.close()
    b = push(S, j, name='Asha Rao', phone='+91 98111 00001', company='Infosys')          # no e-mail this time
    assert b['action'] == 'updated' and b['candidate_id'] == a['candidate_id'] and count(S, 'Asha Rao') == 1
    r = cand(S, a['candidate_id'])
    assert (r['company'], r['ctc_expected'], r['email'], r['stage']) == ('Infosys', 30, 'asha@x.com', 'Interview')
    assert 'asha-rao' in r['linkedin_url']
    ev = cl(S).get('/api/candidates/%d/journey' % r['id']).get_json()['events']
    assert any('Company: TCS → Infosys' in e['text'] for e in ev)


def test_push_on_second_job_is_one_profile_one_cv(S):
    a = push(S, S.IDS['j1'], name='Bala Iyer', phone='9811100002', email='bala@x.com', company='Wipro')
    cv(S, a['candidate_id'], b'cv one', 'old.pdf')
    b = push(S, S.IDS['j2'], name='Bala Iyer', phone='9811100002', company='HCL', designation='Lead')
    assert b['action'] == 'added' and b['candidate_id'] != a['candidate_id'] and b['mandate_id'] == S.IDS['j2']
    x, y = cand(S, a['candidate_id']), cand(S, b['candidate_id'])
    assert y['copied_from'] == x['id'] and x['company'] == y['company'] == 'HCL' and x['cv_path'] == y['cv_path'] != ''
    # newer CV on one job shows on both; the older one is kept and can be opened
    cv(S, y['id'], b'cv two', 'new.pdf')
    x2, y2 = cand(S, x['id']), cand(S, y['id'])
    assert x2['cv_path'] == y2['cv_path'] != x['cv_path'] and x2['cv_original_name'] == 'new.pdf'
    old = cl(S).get('/api/candidates/%d/old-cvs' % x['id']).get_json()['cvs']
    assert [o['cv_original_name'] for o in old] == ['old.pdf']
    r = cl(S).get('/api/cv/' + old[0]['cv_path'])
    assert r.status_code == 200 and r.data == b'cv one'
    assert cl(S, 'b').get('/api/cv/' + old[0]['cv_path']).status_code in (403, 404)
    assert cl(S, 'b').get('/api/candidates/%d/old-cvs' % x['id']).status_code == 404
    assert cl(S, 'rec').get('/api/cv/' + old[0]['cv_path']).status_code in (403, 404)       # not their job
    # same file again: not kept twice
    cv(S, x['id'], b'cv two', 'new.pdf')
    assert len(cl(S).get('/api/candidates/%d/old-cvs' % x['id']).get_json()['cvs']) == 1
    # journey shows both jobs, labelled
    ev = cl(S).get('/api/candidates/%d/journey' % x['id']).get_json()['events']
    assert {e['job'] for e in ev} == {'Java Lead — Acme', 'Architect — Acme'}
    # deleting the first record keeps the person, their CVs and the link
    assert cl(S).delete('/api/candidates/%d' % x['id']).status_code == 200
    assert cand(S, y['id'])['copied_from'] == 0
    assert len(cl(S).get('/api/candidates/%d/old-cvs' % y['id']).get_json()['cvs']) == 1
    full = os.path.join(S.CV_DIR, old[0]['cv_path'])
    assert os.path.exists(full)
    cl(S).delete('/api/candidates/%d' % y['id'])
    assert not os.path.exists(full)


def test_central_moves_to_job_and_back_makes_no_copy(S):
    a = push(S, 'central', name='Chitra Das', phone='9811100003', email='chitra@x.com', company='LTI')
    b = push(S, S.IDS['j1'], name='Chitra Das', phone='9811100003', company='LTI')
    assert b['candidate_id'] == a['candidate_id'] and cand(S, b['candidate_id'])['mandate_id'] == S.IDS['j1']
    c = push(S, 'central', name='Chitra Das', phone='9811100003', company='Mindtree')
    assert c['candidate_id'] == a['candidate_id'] and c['central'] is False and count(S, 'Chitra Das') == 1
    assert cand(S, a['candidate_id'])['company'] == 'Mindtree'


def test_same_phone_other_name_is_asked_not_merged(S):
    a = push(S, S.IDS['j1'], name='Deepak Nair', phone='9811100004', company='ABB')
    b = push(S, S.IDS['j1'], name='Farida Khan', phone='9811100004', company='Siemens')
    assert b['candidate_id'] != a['candidate_id'] and cand(S, a['candidate_id'])['company'] == 'ABB'
    q = cl(S).get('/api/candidates/%d/same-person' % b['candidate_id']).get_json()['checks']
    assert [(x['id'], x['reason']) for x in q] == [(a['candidate_id'], 'phone')]
    url = '/api/candidates/%d/same-person' % b['candidate_id']
    assert cl(S, 'b').post(url, json={'other_id': a['candidate_id'], 'same': True}).status_code == 404
    assert cl(S).post(url, json={'other_id': a['candidate_id'], 'same': False}).get_json()['ok']
    assert cl(S).get(url).get_json()['checks'] == [] and cand(S, b['candidate_id'])['copied_from'] == 0


LI = {'name': 'Gauri Joshi', 'headline': 'Head of Design', 'designation': 'Head of Design', 'company': 'Avaada Energy Pvt Ltd',
      'location': 'Pune', 'experience': 12, 'key_skills': ['LinkedIn skill'], 'education': [],
      'work_history': [{'company': 'Avaada Energy', 'designation': 'Head of Design', 'start_date': 'Mar 2026', 'end_date': 'Present', 'is_current': True},
                       {'company': 'Tata Power', 'designation': 'Design Lead', 'start_date': 'Jan 2020', 'end_date': 'Feb 2026', 'is_current': False}]}


def li(S, url, mid='central', **f):
    r = cl(S).post('/api/assistant/linkedin/save', json={'target': 'candidate', 'url': url, 'mandate_id': mid, 'fields': dict(LI, **f)})
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def test_linkedin_updates_only_the_latest_facts(S):
    a = push(S, S.IDS['j1'], name='Gauri Joshi', phone='9811100005', email='gauri@x.com', company='Tata Power', designation='Design Lead',
             ctc_current=40, key_skills=['PLC', 'SCADA'], linkedin_url='https://www.linkedin.com/in/gauri-joshi/',
             work_history=[{'company': 'Tata Power', 'designation': 'Design Lead', 'start_date': 'Jan 2020', 'is_current': True, 'description': 'From the CV'},
                           {'company': 'KEC', 'designation': 'Engineer', 'start_date': '2015', 'end_date': '2019'}])
    cid = a['candidate_id']
    cv(S, cid, b'gauri cv', 'gauri.docx')
    before = cand(S, cid)
    r = li(S, 'https://in.linkedin.com/in/gauri-joshi/?x=1')
    assert r['candidate_id'] == cid and r['action'] == 'updated' and count(S, 'Gauri Joshi') == 1
    c = cand(S, cid)
    assert (c['company'], c['designation'], c['location']) == ('Avaada Energy Pvt Ltd', 'Head of Design', 'Pune')
    for k in ('phone', 'email', 'ctc_current', 'cv_path', 'cv_original_name', 'key_skills', 'mandate_id', 'stage'):
        assert c[k] == before[k], k
    wh = rows(S, 'SELECT * FROM work_history WHERE candidate_id=? ORDER BY sort_order, id', cid)
    assert [(w['company'], w['is_current']) for w in wh] == [('Avaada Energy', 1), ('Tata Power', 0), ('KEC', 0)]
    assert wh[1]['description'] == 'From the CV' and wh[1]['end_date'] == 'Feb 2026'


def test_linkedin_without_contact_asks_then_joins(S):
    a = push(S, S.IDS['j1'], name='Hemant Kulkarni', phone='9811100006', company='Suzlon Energy Limited', ctc_current=22)
    cv(S, a['candidate_id'], b'hemant cv', 'hemant.pdf')
    r = li(S, 'https://www.linkedin.com/in/hemant-k/', mid=S.IDS['j2'], name='Hemant Kulkarni', company='Suzlon Energy',
           work_history=[{'company': 'Suzlon Energy', 'designation': 'GM', 'is_current': True}], designation='GM')
    n = r['candidate_id']
    assert n != a['candidate_id'] and cand(S, n)['copied_from'] == 0
    url = '/api/candidates/%d/same-person' % n
    assert [(x['id'], x['reason']) for x in cl(S).get(url).get_json()['checks']] == [(a['candidate_id'], 'name_company')]
    assert cl(S).post(url, json={'other_id': a['candidate_id'], 'same': True}).get_json()['ok']
    for cid in (a['candidate_id'], n):
        c = cand(S, cid)
        assert (c['phone'], c['designation'], c['ctc_current'], c['cv_original_name']) == ('9811100006', 'GM', 22, 'hemant.pdf')
    assert cand(S, n)['copied_from'] == a['candidate_id'] and cand(S, n)['mandate_id'] == S.IDS['j2']
    # a different employer is not even asked
    li(S, 'https://www.linkedin.com/in/other-hemant/', name='Hemant Kulkarni', company='Zomato', work_history=[])
    x = rows(S, "SELECT id FROM candidates WHERE linkedin_url LIKE '%other-hemant%'")[0]['id']
    assert cl(S).get('/api/candidates/%d/same-person' % x).get_json()['checks'] == []


def test_typed_and_pasted_people(S):
    a = push(S, S.IDS['j1'], name='Ila Menon', phone='9811100007', company='BHEL', key_skills=['HVDC', 'Relay'])
    r = cl(S).post('/api/mandates/%d/candidates/manual' % S.IDS['j2'], json={'name': 'Ila Menon', 'company': 'GE', 'phone': '9811100007', 'key_skills': ['X']}).get_json()
    assert r['ok'] and r['existing'] and r['id'] != a['candidate_id']
    c = cand(S, r['id'])
    assert c['company'] == 'GE' and json.loads(c['key_skills']) == ['HVDC', 'Relay'] and c['stage'] == 'Screening'
    r = cl(S).post('/api/central-db/add', json={'name': 'Ila Menon', 'company': 'GE', 'phone': '9811100007'}).get_json()
    assert r['existing'] and count(S, 'Ila Menon') == 2
    r = cl(S).post('/api/central-db/bulk', json={'candidates': [{'name': 'Ila Menon', 'company': 'GE', 'phone': '9811100007'},
                                                               {'name': 'Jai Paul', 'company': 'GE', 'phone': '9811100008'}]}).get_json()
    assert (r['added'], r['updated']) == (1, 1) and count(S, 'Ila Menon') == 2
    r = cl(S).post('/api/agent/add-to-pipeline', json={'candidate_id': rows(S, "SELECT id FROM candidates WHERE name='Jai Paul'")[0]['id'], 'mandate_id': S.IDS['j1']}).get_json()
    assert r['ok'] and count(S, 'Jai Paul') == 1


def test_other_company_is_never_matched(S):
    a = push(S, S.IDS['j1'], name='Kabir Shah', phone='9811100009', email='kabir@x.com', company='ABB')
    b = push(S, S.IDS['jb'], who='b', name='Kabir Shah', phone='9811100009', email='kabir@x.com', company='Other')
    assert b['action'] == 'added' and cand(S, a['candidate_id'])['company'] == 'ABB' and cand(S, b['candidate_id'])['copied_from'] == 0
