"""
Vector matching tabs — modules/matching.py

Run:   pytest test_matching.py -q
Real server.py, real migrations, real access guard. Vectors are tiny (3-d)
so the expected ranking is obvious: cosine similarity only, no keywords.
"""
import os
import sys
import json
import tempfile

import pytest
import numpy as np

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

CO, OTHER = 961, 962
ADMIN, RIYA, OADMIN = 9601, 9602, 9603
M_A, M_B, M_R, M_POOL, M_CLOSED, M_NOJD, M_O = 96101, 96102, 96103, 96104, 96105, 96106, 96107
C1, C2, C3, C4, C5, C6, C_R, C_O = 96201, 96202, 96203, 96204, 96205, 96206, 96207, 96208


def blob(v):
    return np.asarray(v, dtype=np.float32).tobytes()


@pytest.fixture(scope='module')
def srv():
    os.environ.setdefault('DATA_DIR', tempfile.mkdtemp(prefix='match_'))
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        import server
    server.app.config['TESTING'] = True
    conn = server.get_db(); c = conn.cursor(); now = server.ts()

    def ins(t, **kw):
        c.execute(f"INSERT OR REPLACE INTO {t} ({','.join(kw)}) VALUES ({','.join('?' * len(kw))})", list(kw.values()))

    ins('companies', id=CO, name='Match Co', status='active', created_at=now)
    ins('companies', id=OTHER, name='Other Co', status='active', created_at=now)
    for uid, un, co, adm in ((ADMIN, 'mt_admin', CO, 1), (RIYA, 'mt_riya', CO, 0), (OADMIN, 'mt_other', OTHER, 1)):
        ins('users', id=uid, username=un, password_hash='x', display_name=un, role='user', status='approved',
            company_id=co, is_company_admin=adm, created_at=now)
    for mid, role, client, status, who, co in ((M_A, 'Solar Design Engineer', 'L&T', 'active', ADMIN, CO),
                                               (M_B, 'Sales Manager', 'Resolven', 'active', ADMIN, CO),
                                               (M_R, 'Riya Job', 'RiyaClient', 'active', RIYA, CO),
                                               (M_POOL, 'Central Database', 'save for later', 'central', ADMIN, CO),
                                               (M_CLOSED, 'Old Job', 'OldCo', 'closed', ADMIN, CO),
                                               (M_NOJD, 'No JD Job', 'X', 'active', ADMIN, CO),
                                               (M_O, 'Other Job', 'Other', 'active', OADMIN, OTHER)):
        ins('mandates', id=mid, role=role, client=client, status=status, owner_id=co, assigned_user_id=who,
            created_at=now, jd='' if mid == M_NOJD else role + ' JD')
    c.execute("INSERT OR REPLACE INTO tenant_settings (company_id, key, value) VALUES (?,?,?)",
              (CO, 'central_mandate_id', str(M_POOL)))
    for mid, v in ((M_A, [1, 0, 0]), (M_B, [0, 1, 0]), (M_R, [0, 0, 1]), (M_CLOSED, [1, 0, 0]), (M_O, [1, 0, 0]),
                   (M_NOJD, [0.1, 0.9, 0])):
        c.execute("INSERT OR REPLACE INTO mandate_vectors (mandate_id, embedding_vec, status) VALUES (?,?,'completed')",
                  (mid, blob(v)))

    def cand(cid, mid, name, stage, vec, phone, co=CO, cv=''):
        kw = dict(id=cid, mandate_id=mid, name=name, stage=stage, phone=phone, owner_id=co, created_at=now,
                  company='Co ' + name, designation='Engineer', key_skills='["solar"]', cv_path=cv,
                  ctc_current=10, recruiter_feedback='old feedback', placement_fee=50000)
        if vec:
            kw.update(embedding=json.dumps(vec), embedding_vec=blob(vec), embedding_status='completed',
                      embedding_text_version='candidate-template-v2')
        ins('candidates', **kw)

    cand(C1, M_B, 'Asha Active', 'Interested', [0.9, 0.1, 0], '9811100001', cv='asha.pdf')
    cand(C2, M_POOL, 'Pooja Pool', 'Central DB', [0.8, 0.2, 0], '9811100002')
    cand(C3, M_A, 'Already Here', 'Screening', [1, 0, 0], '9811100003')
    cand(C4, M_B, 'Nitesh NotSuitable', 'Not Suitable', [0.1, 0.9, 0], '9811100004')
    cand(C5, M_B, 'No Vector', 'Screening', None, '9811100005')
    cand(C6, M_CLOSED, 'Asha Duplicate', 'Placed', [0.9, 0.1, 0], '+91 98111 00001')   # same phone as C1
    cand(C_R, M_R, 'Riya Cand', 'Screening', [0.2, 0, 0.9], '9811100007')
    cand(C_O, M_O, 'Other Agency', 'Screening', [1, 0, 0], '9811100008', co=OTHER)
    ins('work_history', candidate_id=C1, company='Tata Power', designation='Design Engineer', is_current=1, sort_order=1)
    c.execute("INSERT OR IGNORE INTO mandate_assignees (company_id, mandate_id, user_id, is_primary, added_by, added_at, is_active) "
              "VALUES (?,?,?,1,?,?,1)", (CO, M_R, RIYA, RIYA, now))
    conn.commit(); conn.close()
    yield server


def cl(server, uid):
    c = server.app.test_client()
    with c.session_transaction() as s:
        s['user_id'] = uid
    return c


def test_mandate_matching_ranks_by_vector_and_dedupes(srv):
    a = cl(srv, ADMIN)
    r = a.get(f'/api/match/mandate/{M_A}/candidates').get_json()
    ids = [x['id'] for x in r['results']]
    assert C3 not in ids                                   # already in this job
    assert C_O not in ids                                  # other agency never
    c5 = next(x for x in r['results'] if x['id'] == C5)     # v3: no vector -> still listed
    assert c5['vector_score'] is None and c5['parts']['role'] is None and 'no AI score yet' in c5['why']
    assert len({C1, C6} & set(ids)) == 1                   # same person (same phone) shown once
    assert ids.index(C2) > ids.index(C1 if C1 in ids else C6) and ids[-1] == C4   # cosine order
    by = {x['id']: x for x in r['results']}
    assert by[C2]['where'] == 'pool' and by[C2]['action'] == 'move'
    top = by.get(C1) or by.get(C6)
    assert top['action'] == 'copy' and top['score'] > by[C2]['score'] > by[C4]['score']
    assert by[C4]['where'] == 'dead'
    assert r['not_embedded'] >= 1
    # minimum match filter
    hi = a.get(f'/api/match/mandate/{M_A}/candidates?min=95').get_json()['results']
    assert C4 not in [x['id'] for x in hi]


def test_add_copies_or_moves(srv):
    a = cl(srv, ADMIN)
    r = a.post(f'/api/match/mandate/{M_A}/add', json={'candidate_ids': [C1, C2], 'scores': {str(C1): 99.4}}).get_json()
    st = {x['id']: x for x in r['results']}
    assert r['added'] == 2 and st[C1]['status'] == 'copied' and st[C2]['status'] == 'moved'
    conn = srv.get_db()
    new = conn.execute('SELECT * FROM candidates WHERE id=?', (st[C1]['new_id'],)).fetchone()
    orig = conn.execute('SELECT * FROM candidates WHERE id=?', (C1,)).fetchone()
    # the copy: same person, fresh pipeline state, vector + resume + history carried over
    assert new['mandate_id'] == M_A and new['stage'] == 'Screening' and new['copied_from'] == C1
    assert (new['name'], new['phone'], new['cv_path']) == (orig['name'], orig['phone'], 'asha.pdf')
    assert new['embedding_vec'] == orig['embedding_vec'] and new['embedding_status'] == 'completed'
    assert not new['recruiter_feedback'] and not new['placement_fee']
    assert conn.execute('SELECT company FROM work_history WHERE candidate_id=?', (new['id'],)).fetchone()[0] == 'Tata Power'
    note = conn.execute('SELECT note FROM stage_history WHERE candidate_id=?', (new['id'],)).fetchone()[0]
    assert '99.4% match' in note and 'Sales Manager' in note and 'Interested' in note
    # the original pipeline is untouched
    assert (orig['mandate_id'], orig['stage']) == (M_B, 'Interested')
    # pool candidate moved, starts at Screening
    p = conn.execute('SELECT mandate_id, stage FROM candidates WHERE id=?', (C2,)).fetchone()
    assert (p['mandate_id'], p['stage']) == (M_A, 'Screening')
    conn.close()
    # adding again (original, its copy, or the same-phone duplicate) does nothing
    again = a.post(f'/api/match/mandate/{M_A}/add', json={'candidate_ids': [C1, C6, st[C1]['new_id']]}).get_json()
    assert again['added'] == 0 and {x['status'] for x in again['results']} == {'already_in_job'}
    ids = [x['id'] for x in a.get(f'/api/match/mandate/{M_A}/candidates').get_json()['results']]
    assert not ({C1, C2, C6, st[C1]['new_id']} & set(ids))
    # the person is not offered back to job B either (their original lives there)
    ids_b = [x['id'] for x in a.get(f'/api/match/mandate/{M_B}/candidates').get_json()['results']]
    assert not ({C1, C6, st[C1]['new_id']} & set(ids_b))


def test_candidate_job_matching(srv):
    a = cl(srv, ADMIN)
    r = a.get(f'/api/match/candidate/{C4}/jobs').get_json()
    jobs = [x['mandate_id'] for x in r['results']]
    assert jobs[0] == M_B                                  # [0.1,0.9,0] fits the Sales JD best
    assert M_CLOSED not in jobs and M_POOL not in jobs and M_O not in jobs   # active, own agency only
    assert M_NOJD not in jobs                              # a job with no JD is never 'matched'
    assert {x['mandate_id']: x['in_this_job'] for x in r['results']}[M_B] is True
    r1 = a.get(f'/api/match/candidate/{C1}/jobs').get_json()
    flags = {x['mandate_id']: x['in_this_job'] for x in r1['results']}
    assert flags[M_A] is True and flags[M_B] is True       # copy in A, original in B
    assert r1['resume_in_vector'] is True
    # not embedded yet -> queued, friendly message
    p = a.get(f'/api/match/candidate/{C5}/jobs').get_json()
    assert p['pending'] and not p['results']
    conn = srv.get_db()
    assert conn.execute("SELECT COUNT(*) FROM embedding_jobs WHERE candidate_id=?", (C5,)).fetchone()[0] >= 1
    conn.close()


def test_job_without_jd(srv):
    r = cl(srv, ADMIN).get(f'/api/match/mandate/{M_NOJD}/candidates').get_json()
    assert r['pending'] and 'no JD' in r['message']


def test_scope_and_isolation(srv):
    riya, other = cl(srv, RIYA), cl(srv, OADMIN)
    assert riya.get(f'/api/match/mandate/{M_A}/candidates').status_code == 404     # not her job
    assert riya.post(f'/api/match/mandate/{M_A}/add', json={'candidate_ids': [C4]}).status_code == 404
    mine = [x['id'] for x in riya.get(f'/api/match/mandate/{M_R}/candidates').get_json()['results']]
    assert C4 not in mine and C_O not in mine            # admin's pipeline + other agency hidden
    r = riya.post(f'/api/match/mandate/{M_R}/add', json={'candidate_ids': [C4]})
    assert r.status_code == 404 or r.get_json()['added'] == 0
    assert riya.get(f'/api/match/candidate/{C4}/jobs').status_code == 404
    jobs = [x['mandate_id'] for x in riya.get(f'/api/match/candidate/{C_R}/jobs').get_json()['results']]
    assert jobs == [M_R]                                  # only jobs she is assigned to
    for path in (f'/api/match/mandate/{M_A}/candidates', f'/api/match/candidate/{C1}/jobs'):
        assert other.get(path).status_code == 404
    assert other.post(f'/api/match/mandate/{M_O}/add', json={'candidate_ids': [C1]}).get_json()['added'] == 0


# ── read-only diagnosis ──────────────────────────────────────────────────
def test_diag_overview_and_job(srv):
    a = cl(srv, ADMIN)
    conn = srv.get_db()
    conn.execute("UPDATE candidates SET embedding_text='Engineer\nResume:\nPV design' WHERE id=?", (C3,))
    conn.commit(); conn.close()
    o = a.get('/api/match/diag/overview').get_json()
    c = o['candidates']
    assert c['with_vector'] >= 6 and c['without_vector'] >= 1 and c['resume_text_in_vector'] == 1
    assert c['cv_attached_but_not_in_vector'] >= 1               # C1 has asha.pdf, text has no Resume:
    assert o['mixed_dimensions'] is False and o['embedding_call']['task_mode_used'] is False
    assert o['jobs']['active_without_jd'] == 1                   # M_NOJD
    j = a.get(f'/api/match/diag/job/{M_A}').get_json()
    d = j['distribution']
    assert d['count'] >= 6 and d['max'] >= d['p90'] >= d['median'] >= d['p10'] >= d['min']
    assert j['top15'][0]['score'] == d['max'] and sum(h['n'] for h in j['histogram']) == d['count']
    assert C_O not in [x['id'] for x in j['top15'] + j['bottom5']]  # own agency only


def test_diag_compare_with_mocked_jina(srv, monkeypatch):
    import requests
    a = cl(srv, ADMIN)
    calls = []

    class R:
        status_code = 200
        def __init__(self, body): self._b = body; self.text = json.dumps(body)
        def json(self): return self._b

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append((url, json))
        if url.endswith('/rerank'):
            n = len(json['documents'])
            return R({'results': [{'index': i, 'relevance_score': (n - i) / n} for i in range(n)]})
        k = len(json['input'])
        return R({'data': [{'embedding': [1.0, float(i), 0.0]} for i in range(k)]})
    monkeypatch.setattr(requests, 'post', fake_post)
    orig = srv.get_setting
    monkeypatch.setattr(srv, 'get_setting', lambda k, d='': 'jina-test' if k == 'embedding_api_key' else orig(k, d))
    r = a.post(f'/api/match/diag/job/{M_A}/compare').get_json()
    assert r['ok'], r
    tasks = [c[1].get('task') for c in calls if c[0].endswith('/embeddings')]
    assert tasks == ['retrieval.query', 'retrieval.passage']       # the fix being evaluated
    rr = [c[1] for c in calls if c[0].endswith('/rerank')][0]
    assert not any(doc.split('\n')[0].strip() in ('Asha Active', 'Pooja Pool') for doc in rr['documents'])  # name line removed
    it = r['items'][0]
    assert {'score', 'task_mode', 'rerank', 'score_rank', 'rerank_rank'} <= set(it)
    assert set(r['spread']) == {'current', 'task_mode', 'rerank'}
    # nothing was written
    conn = srv.get_db()
    assert conn.execute("SELECT COUNT(*) FROM candidates WHERE embedding_text LIKE '%retrieval%'").fetchone()[0] == 0
    conn.close()


def test_diag_admin_only(srv):
    for path in ('/api/match/diag/overview', f'/api/match/diag/job/{M_R}'):
        assert cl(srv, RIYA).get(path).status_code in (403, 404)
    assert cl(srv, RIYA).post(f'/api/match/diag/job/{M_R}/compare').status_code in (403, 404)
    assert cl(srv, OADMIN).get(f'/api/match/diag/job/{M_A}').status_code == 404


# ── ranking: limits, exclusions, client rejections, "Not a fit", AI check ─────
M_LIM, M_LT2 = 96108, 96109
G_OK, G_OVER, G_EPC, G_REJ, G_FAR, G_UNK = 96211, 96212, 96213, 96214, 96215, 96216


@pytest.fixture(scope='module')
def ranked(srv):
    conn = srv.get_db(); c = conn.cursor(); now = srv.ts()

    def ins(t, **kw):
        c.execute(f"INSERT OR REPLACE INTO {t} ({','.join(kw)}) VALUES ({','.join('?' * len(kw))})", list(kw.values()))
    ins('mandates', id=M_LIM, role='Solar Design Engineer', client='L&T', status='active', owner_id=CO,
        assigned_user_id=ADMIN, created_at=now, jd='PV plant design JD', location='Pune', exp_min=5, exp_max=10,
        ctc_max=15, boolean_query='solar AND (pvsyst OR autocad) NOT EPC')
    ins('mandates', id=M_LT2, role='Old L&T job', client='l&t ', status='closed', owner_id=CO,
        assigned_user_id=ADMIN, created_at=now, jd='x')
    c.execute("INSERT OR REPLACE INTO mandate_vectors (mandate_id, embedding_vec, status) VALUES (?,?,'completed')",
              (M_LIM, blob([1, 0, 0])))

    def cand(cid, mid, name, vec, stage='Central DB', **kw):
        row = dict(id=cid, mandate_id=mid, name=name, stage=stage, phone='98222%05d' % (cid % 100000), owner_id=CO,
                   created_at=now, company='Tata Power', designation='Solar Design Engineer', experience=7,
                   ctc_current=12, location='Pune', key_skills='["solar", "PVsyst"]',
                   embedding=json.dumps(vec), embedding_vec=blob(vec), embedding_status='completed',
                   embedding_text_version='candidate-template-v2')
        row.update(kw)
        ins('candidates', **row)
    cand(G_OK, M_POOL, 'Good Fit', [0.90, 0.10, 0.05])
    cand(G_OVER, M_POOL, 'Over Budget', [0.99, 0.01, 0], ctc_current=30)                  # closest vector of all
    cand(G_EPC, M_POOL, 'Epc Person', [0.98, 0.02, 0], designation='EPC Solar Engineer')
    cand(G_REJ, M_LT2, 'Rejected Before', [0.97, 0.03, 0], stage='Client Rejected on Paper')
    cand(G_FAR, M_POOL, 'Far City', [0.85, 0.15, 0.05], location='Chennai')
    cand(G_UNK, M_POOL, 'Thin Profile', [0.80, 0.20, 0.05], experience=0, ctc_current=0, location='')
    conn.commit(); conn.close()
    return srv


def test_ranking_uses_limits_not_just_the_vector(ranked):
    a = cl(ranked, ADMIN)
    r = a.get(f'/api/match/mandate/{M_LIM}/candidates').get_json()
    ids = [x['id'] for x in r['results']]
    assert G_OVER not in ids and G_EPC not in ids and G_REJ not in ids   # out of range: hidden by default
    assert r['out_of_range'] >= 3
    assert ids.index(G_OK) < ids.index(G_FAR)                             # same city beats relocation
    by = {x['id']: x for x in r['results']}
    ok = by[G_OK]
    assert ok['parts']['exp'] == 100 and ok['parts']['ctc'] == 100 and ok['parts']['location'] == 100
    assert ok['skills']['total'] == 2 and ok['skills']['hit'] == 2         # solar, pvsyst/autocad
    assert 'relocation' in by[G_FAR]['flags']
    assert by[G_UNK]['parts']['exp'] is None and not by[G_UNK]['out_of_range']
    assert r['job_limits']['excluded'] == ['epc'] and r['job_limits']['ctc_max'] == 15
    # show_out lists them, below everyone in range, with the reason
    o = a.get(f'/api/match/mandate/{M_LIM}/candidates?show_out=1').get_json()['results']
    byo = {x['id']: x for x in o}
    assert byo[G_OVER]['out_of_range'] and 'over the 15 LPA budget' in byo[G_OVER]['why_out'][0]
    assert 'excludes' in byo[G_EPC]['why_out'][0]
    assert any('Rejected by L&T' in w for w in byo[G_REJ]['why_out'])
    flags = [x['out_of_range'] for x in o]
    assert flags == sorted(flags)                                         # in range first, then out of range
    assert max(x['score'] for x in o if x['out_of_range']) <= 44


def test_not_a_fit_hides_and_can_be_undone(ranked):
    a = cl(ranked, ADMIN)
    r = a.post(f'/api/match/mandate/{M_LIM}/feedback', json={'candidate_id': G_FAR, 'reason': 'only Pune'}).get_json()
    assert r['ok']
    res = a.get(f'/api/match/mandate/{M_LIM}/candidates').get_json()
    assert G_FAR not in [x['id'] for x in res['results']] and res['not_a_fit'] == 1
    hid = a.get(f'/api/match/mandate/{M_LIM}/candidates?show_hidden=1').get_json()['results']
    assert {x['id']: x for x in hid}[G_FAR]['not_a_fit_reason'] == 'only Pune'
    # other jobs are not affected
    assert a.post(f'/api/match/mandate/{M_LIM}/feedback', json={'candidate_id': G_FAR, 'verdict': 'clear'}).get_json()['ok']
    assert G_FAR in [x['id'] for x in a.get(f'/api/match/mandate/{M_LIM}/candidates').get_json()['results']]
    a.post(f'/api/match/mandate/{M_LIM}/feedback', json={'candidate_id': G_FAR, 'reason': 'only Pune'})
    # scope: a recruiter without the job cannot mark, another agency cannot either
    assert cl(ranked, RIYA).post(f'/api/match/mandate/{M_LIM}/feedback', json={'candidate_id': G_OK}).status_code == 404
    assert cl(ranked, OADMIN).post(f'/api/match/mandate/{M_LIM}/feedback', json={'candidate_id': G_OK}).status_code == 404


def test_ai_check_blends_and_is_cached(ranked, monkeypatch):
    from modules import naukri_screen as ns
    a = cl(ranked, ADMIN)
    seen = {}

    def fake_chunks(core, key, system, chunks, facts):
        seen['system'] = system
        seen['cards'] = [c for ch in chunks for c in ch]
        seen['facts'] = facts
        out = []
        for ch in chunks:
            res = []
            for c in ch:
                good = int(c['key']) == G_OK
                res.append({'key': c['key'], 'role_fit': 4 if good else 1, 'domain_fit': 4 if good else 1,
                            'core_fit': 3 if good else 0, 'rule_break': '', 'reason': 'fits' if good else 'weak',
                            'flags': []})
            out.append(({'results': res}, None))
        return out
    monkeypatch.setattr(ns, '_screen_chunks', fake_chunks)
    monkeypatch.setattr(ns, '_deepseek_key', lambda core: 'ds-test')
    r = a.post(f'/api/match/mandate/{M_LIM}/ai-check', json={'candidate_ids': [G_OK, G_UNK, C_O]}).get_json()
    assert r['ok'] and r['checked'] == 2                                  # other agency's person skipped
    v = {x['id']: x for x in r['results']}
    assert v[G_OK]['verdict'] == 'open' and v[G_UNK]['verdict'] == 'skip'
    card = [c for c in seen['cards'] if c['key'] == str(G_OK)][0]['text']
    assert card.startswith('Current: Solar Design Engineer at Tata Power') and '98222' not in card   # phone never sent
    assert seen['facts'][str(G_OK)]['exp'] == 7 and seen['facts'][str(G_OK)]['location_ok'] is True
    assert 'NOT A FIT' in seen['system'] and 'only Pune' in seen['system']   # the recruiter's marks teach the AI
    res = {x['id']: x for x in a.get(f'/api/match/mandate/{M_LIM}/candidates').get_json()['results']}
    assert res[G_OK]['ai']['verdict'] == 'open' and res[G_UNK]['ai']['verdict'] == 'skip'
    assert res[G_UNK]['score'] <= 44 and res[G_OK]['score'] > res[G_UNK]['score']
    # a changed profile voids that person's check; the others stay
    conn = ranked.get_db()
    conn.execute("UPDATE candidates SET designation='Sr. Solar Design Engineer' WHERE id=?", (G_UNK,)); conn.commit(); conn.close()
    res = {x['id']: x for x in a.get(f'/api/match/mandate/{M_LIM}/candidates').get_json()['results']}
    assert 'ai' not in res[G_UNK] and res[G_OK]['ai']['verdict'] == 'open'
    # a changed job voids all of them
    conn = ranked.get_db()
    conn.execute("UPDATE mandates SET jd='PV plant design JD, now with storage' WHERE id=?", (M_LIM,)); conn.commit(); conn.close()
    res = {x['id']: x for x in a.get(f'/api/match/mandate/{M_LIM}/candidates').get_json()['results']}
    assert 'ai' not in res[G_OK]


def test_ai_check_guards(ranked, monkeypatch):
    from modules import naukri_screen as ns
    a = cl(ranked, ADMIN)
    monkeypatch.setattr(ns, '_deepseek_key', lambda core: '')
    assert a.post(f'/api/match/mandate/{M_LIM}/ai-check', json={'candidate_ids': [G_OK]}).status_code == 400
    assert a.post(f'/api/match/mandate/{M_LIM}/ai-check', json={}).status_code == 400
    assert cl(ranked, OADMIN).post(f'/api/match/mandate/{M_LIM}/ai-check', json={'candidate_ids': [G_OK]}).status_code == 404


def test_jd_vector_text_leaves_out_what_a_vector_cannot_use(srv):
    m = {'role': 'Solar Design Engineer', 'client': 'L&T', 'location': 'Pune', 'ctc_min': 8, 'ctc_max': 15,
         'boolean_query': 'solar AND pvsyst NOT EPC', 'jd': 'Design PV plants'}
    vec_txt = srv.mandate_jd_text(m, for_embedding=True)
    full = srv.mandate_jd_text(m)
    assert 'L&T' not in vec_txt and 'LPA' not in vec_txt and 'epc' not in vec_txt.lower() and 'pvsyst' in vec_txt
    assert 'Client: L&T' in full and 'Excluded: epc' in full and 'CTC Range' in full     # prompts keep everything
    assert srv.JD_TEXT_TEMPLATE == 'jd-template-v5'
