"""
Matching audit (Dec 2026) — one test per confirmed cause, see MATCHING_AUDIT.md.

Written while these behaviours were broken; all but one are fixed since matching
v3. The one still marked xfail(strict) belongs to the move to Google vectors.

  Ranking of the test set:   python test_match_audit.py

All people are made up.
"""
import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from modules import match_rank as mr
from modules import card_facts as cf

MEAN, STD = 0.626, 0.055        # spread seen on a live LV Sales job


def todo(cause):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason='audit cause ' + cause)


# ── the made-up job ──────────────────────────────────────────────────────
JOB = {'role': 'Area Sales Manager - LV', 'client': 'Acme Switchgear', 'location': 'Bangalore',
       'exp_min': 5, 'exp_max': 12, 'ctc_max': 16}
BREAKDOWN = {
    'titles': ['Area Sales Manager - Switchgear', 'Sales Manager - LV Switchgear', 'Key Account Manager - Switchgear',
               'Channel Sales Manager - Electrical'],
    'companies': {'target': ['Schneider Electric India', 'ABB India', 'Siemens India', 'Legrand India', 'C&S Electric',
                             'Tata Power'],
                  'ok': ['Polycab India'], 'avoid': ['Acme Switchgear India Pvt. Ltd.']},
    'core': [{'skill': 'LV switchgear field sales (MCB/MCCB/ACB)', 'equivalents': ['Low voltage switchgear sales']},
             {'skill': 'Selling to panel builders and contractors', 'equivalents': ['Panel builder development']},
             {'skill': 'Channel partner order generation', 'equivalents': ['Dealer/distributor sales']}],
    'limits': {'locations': ['Bangalore / Bengaluru']},
}


def spec(m=None, breakdown=None, **kw):
    return mr.job_spec(dict(JOB, **(m or {})), BREAKDOWN if breakdown is None else breakdown, **kw)


def person(**kw):
    p = {'designation': 'Area Sales Manager', 'company': 'Siemens Ltd', 'experience': 8, 'ctc_current': 12,
         'location': 'Bangalore', 'key_skills': '["MCB", "MCCB", "ACB", "panel builders", "contractors", "dealers"]'}
    p.update(kw)
    return p


def run(p, s=None, sim=0.72):
    return mr.score(p, s or spec(), sim, MEAN, STD)


# ── test set: (label, group, similarity, profile) ────────────────────────
# The similarity is chosen by hand in the range the live job shows: everybody
# in the LV switchgear world sits close together, whatever their function.
SALES = '["LV switchgear", "MCCB", "ACB", "panel builders", "contractors", "channel sales"]'
PEOPLE = [
    ('P01 Area Sales Manager @ Siemens', 'ideal', .75, person(key_skills=SALES)),
    ('P02 Sales Manager LV @ ABB', 'ideal', .75, person(designation='Sales Manager LV', company='ABB Ltd', key_skills=SALES)),
    ('P03 Key Account Manager @ Schneider', 'ideal', .75, person(designation='Key Account Manager', company='Schneider Electric', key_skills=SALES, ctc_current=15)),
    ('P04 Channel Sales Manager @ Legrand', 'ideal', .74, person(designation='Channel Sales Manager', company='Legrand', key_skills=SALES)),
    ('P05 Sr Sales Engineer @ C&S', 'ideal', .74, person(designation='Sr. Sales Engineer', company='C and S Electric Ltd', key_skills=SALES, experience=6)),
    ('P06 Sales Manager @ regional panel maker', 'acceptable', .72, person(designation='Sales Manager', company='Orbit Panels', key_skills=SALES)),
    ('P07 Territory Manager @ Polycab', 'acceptable', .70, person(designation='Territory Sales Manager', company='Polycab', key_skills='["MCB", "distributors"]')),
    ('P08 Project Sales Manager, exp 13', 'acceptable', .71, person(designation='Project Sales Manager', company='Nova Electric', key_skills=SALES, experience=13)),
    ('P09 Business Development Manager', 'nearby', .70, person(designation='Business Development Manager', company='Nova Electric', key_skills='["LV switchgear", "business development"]')),
    ('P10 Marketing Manager', 'nearby', .68, person(designation='Marketing Manager', company='Orbit Panels', key_skills='["product marketing", "switchgear"]')),
    ('P11 Application Engineer', 'nearby', .71, person(designation='Application Engineer', company='Siemens Ltd', key_skills='["LV switchgear", "MCCB", "ACB"]')),
    ('P12 Tendering Engineer', 'nearby', .71, person(designation='Tendering Engineer', company='ABB Ltd', key_skills='["tendering", "LV panels"]')),
    ('P13 Production Manager @ C&S Electric', 'wrong function', .73, person(designation='Production Manager', company='C&S Electric', key_skills='["LV switchgear", "assembly line", "lean"]')),
    ('P14 Quality Manager @ C&S Electric', 'wrong function', .72, person(designation='Quality Manager', company='C&S Electric', key_skills='["ISO 9001", "MCCB testing"]')),
    ('P15 Procurement Manager @ ABB India', 'wrong function', .71, person(designation='Procurement Manager', company='ABB India', key_skills='["sourcing", "switchgear"]')),
    ('P16 Electrical Design Engineer', 'wrong function', .73, person(designation='Sr. Electrical Design Engineer', company='Nova Electric', key_skills='["AutoCAD", "LV switchgear"]')),
    ('P17 Service Engineer @ Siemens India', 'wrong function', .72, person(designation='Service Engineer', company='Siemens India', key_skills='["ACB servicing", "retrofit"]')),
    ('P18 Solar Sales Manager', 'wrong product', .66, person(designation='Sales Manager - Solar', company='Sunrise Solar', key_skills='["rooftop solar", "EPC sales"]')),
    ('P19 Cable Sales Manager', 'wrong product', .67, person(designation='Area Sales Manager', company='Vertex Cables', key_skills='["LT cables", "HT cables", "dealers"]')),
    ('P20 Sales Manager, 18.5 LPA', 'over budget <=20%', .74, person(designation='Sales Manager LV', company='Siemens Ltd', key_skills=SALES, ctc_current=18.5)),
    ('P21 Sales Manager, 24 LPA', 'over budget >20%', .74, person(designation='Sales Manager LV', company='Siemens Ltd', key_skills=SALES, ctc_current=24)),
    ('P22 Area Sales Manager in Kolkata', 'wrong city', .74, person(key_skills=SALES, location='Kolkata')),
    ('P23 Area Sales Manager in "Kochi, India"', 'wrong city', .74, person(key_skills=SALES, location='Kochi, India')),
    ('P24 Sales Manager, only title + company', 'incomplete', .76, person(designation='Sales Manager', company='Zenith Traders', key_skills='', experience=0, ctc_current=0, location='')),
    ('P25 "Manager", nothing else', 'incomplete', .74, person(designation='Manager', company='', key_skills='', experience=0, ctc_current=0, location='')),
    ('P26 Sales Manager @ the client', 'client employee', .76, person(designation='Sales Manager', company='Acme Switchgear', key_skills=SALES)),
]


def ranking():
    # nobody writes the breakdown perfectly: core items are full phrases, as the AI writes them
    out = [(lab, grp, run(p, sim=sim)) for lab, grp, sim, p in PEOPLE]
    out.sort(key=lambda x: (x[2]['out_of_range'], x[2]['tier'], -x[2]['score']))
    return out


# ══ causes from the brief ════════════════════════════════════════════════
def test_c04_wrong_function_ranks_below_sales():
    r = ranking()
    pos = {lab[:3]: i for i, (lab, _g, _x) in enumerate(r)}
    assert max(pos[p] for p in ('P01', 'P02', 'P03', 'P04', 'P05')) < min(pos[p] for p in ('P13', 'P14', 'P15', 'P16', 'P17'))


@pytest.mark.parametrize('co', ['Siemens Ltd', 'ABB', 'Schneider Electric', 'Legrand', 'C and S Electric Ltd'])
def test_c05_target_company_despite_india_ltd_and(co):
    assert 'target co.' in run(person(company=co))['flags']


def test_c05_avoid_company_despite_suffix():
    s = spec({'client': ''})
    assert run(person(company='Acme Switchgear'), s)['out_of_range']


def test_c05_guard_tata_power_is_not_tata_projects():
    assert 'target co.' in run(person(company='Tata Power'))['flags']
    assert 'target co.' not in run(person(company='Tata Projects'))['flags']


def test_c06_core_skill_partial_credit():
    assert run(person())['skills']['hit'] >= 1


def test_c07_title_partial():
    assert run(person(designation='Area Sales Manager'))['title_fit']


def test_c08_slash_location_from_breakdown():
    assert run(person(location='Bengaluru'), spec({'location': ''}))['parts']['location'] == 100


def test_c09_blank_profile_not_above_complete_one():
    """On a job without core skills, a bare designation beats a full profile
    that is slightly too senior and lives in another city."""
    s = spec(breakdown={'titles': [], 'companies': {}, 'core': []})
    blank = run(person(designation='Manager', company='', key_skills='', experience=0, ctc_current=0, location=''), s)
    full = run(person(location='Kolkata', experience=13), s)
    assert blank['score'] < full['score']


def test_c10_excluded_word_in_skills_is_a_flag():
    s = spec(bool_excluded=['EPC'])
    r = run(person(key_skills='["LV switchgear", "sales to EPC", "MCCB"]'), s)
    assert not r['out_of_range']


def test_c10_up_to_20_percent_over_budget_stays():
    assert not run(person(ctc_current=18.5))['out_of_range']


CARD = 'Asha Example\nSave\n8y 2m\n₹ 12 Lacs\nBengaluru\nCurrent\nArea Sales Manager at %s\nPrevious\nSales Engineer at %s\n'


def test_c11_current_line_reads_next_line():
    assert 'ABB' in cf.current_line(CARD % ('ABB India Ltd', 'Havells'))


def test_c11_target_on_two_line_card():
    assert cf.company_class(CARD % ('ABB India Ltd', 'Havells'), {'target': ['ABB']})[0] == 'target'


def test_c11_avoid_on_two_line_card():
    f = cf.card_facts(CARD % ('Acme Switchgear', 'Havells'), {}, {'avoid': ['Acme Switchgear']})
    v = cf.combine({'role_fit': 4, 'domain_fit': 4, 'core_fit': 3}, f, {})
    assert f['company'] == 'avoid' and v['verdict'] == 'skip'


# ══ causes found during the audit ════════════════════════════════════════
def test_a_city_comma_india_is_not_anywhere():
    assert run(person(location='Kochi, India'))['parts']['location'] == 30


def test_b_state_location_covers_its_cities():
    assert run(person(location='Ahmedabad'), spec({'location': 'Gujarat'}))['parts']['location'] == 100


# ══ causes that need the server ══════════════════════════════════════════
CO, ADMIN, MID, MCLOSED = 971, 9701, 97101, 97102
P_VEC, P_NOVEC, P_REJ = 97201, 97202, 97203
E402 = ('Jina embedding failed — HTTP 402 from https://api.jina.ai/v1/embeddings (model=jina-embeddings-v3): '
        '{"detail":"Insufficient account balance"}')


@pytest.fixture(scope='module')
def srv():
    os.environ.setdefault('DATA_DIR', tempfile.mkdtemp(prefix='maudit_'))
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        import server
    server.app.config['TESTING'] = True
    c = server.get_db(); now = server.ts()

    def ins(t, **kw):
        c.execute(f"INSERT OR REPLACE INTO {t} ({','.join(kw)}) VALUES ({','.join('?' * len(kw))})", list(kw.values()))
    ins('companies', id=CO, name='Audit Co', status='active', created_at=now)
    ins('users', id=ADMIN, username='ma_admin', password_hash='x', display_name='a', role='user', status='approved',
        company_id=CO, is_company_admin=1, created_at=now)
    for mid, st in ((MID, 'active'), (MCLOSED, 'closed')):
        ins('mandates', id=mid, role='LV Sales Manager', client='Acme', status=st, owner_id=CO, assigned_user_id=ADMIN,
            created_at=now, jd='Sell LV switchgear')
    blob = server._vec_to_blob([1.0, 0.0, 0.0])
    c.execute("INSERT OR REPLACE INTO mandate_vectors (mandate_id, embedding_vec, status) VALUES (?,?,'completed')", (MID, blob))
    for cid, vec, stage in ((P_VEC, 1, 'Screening'), (P_NOVEC, 0, 'Screening'), (P_REJ, 1, 'Not Suitable')):
        ins('candidates', id=cid, mandate_id=MCLOSED, name='Person %d' % cid, designation='LV Sales Manager', stage=stage,
            owner_id=CO, created_at=now, phone='90000%05d' % (cid - 97000), embedding='[1.0,0.0,0.0]' if vec else '',
            embedding_vec=blob if vec else None)
    c.commit(); c.close()
    return server


def get(srv):
    a = srv.app.test_client()
    with a.session_transaction() as s:
        s['user_id'] = ADMIN
    return a.get(f'/api/match/mandate/{MID}/candidates?show_out=1').get_json()


def test_c02_person_without_vector_is_listed(srv):
    assert P_NOVEC in [x['id'] for x in get(srv)['results']]


def test_c_rejected_on_closed_job_is_flagged(srv):
    row = next(x for x in get(srv)['results'] if x['id'] == P_REJ)
    assert any('not suitable' in f for f in row['flags'])


def test_c03_no_balance_is_not_retryable(srv):
    assert not srv._is_retryable_embed_error(E402)


def _worker(srv, monkeypatch, cycles):
    import time
    n = {'n': 0}

    class Stop(BaseException):
        pass

    def fake_sleep(_x):
        n['n'] += 1
        if n['n'] > cycles:
            raise Stop()
    monkeypatch.setattr(time, 'sleep', fake_sleep)
    with pytest.raises(Stop):
        srv._embedding_worker_loop()


class _Resp:
    def __init__(self, code, n=1):
        self.status_code, self.text, self.n = code, '{"detail":"Insufficient account balance"}', n

    def json(self):
        return {'data': [{'embedding': [1.0, 0.0, 0.0]}] * self.n}


def test_c03_no_balance_is_one_call_then_a_pause_then_recovery(srv, monkeypatch):
    import requests
    from modules import embed_guard as eg
    c = srv.get_db()
    c.execute("DELETE FROM embedding_jobs")
    ids = [c.execute("INSERT INTO candidates (mandate_id, name, designation, owner_id, created_at) VALUES (?,?,?,?,?)",
                     (MCLOSED, 'Q%d' % i, 'Engineer', CO, srv.ts())).lastrowid for i in range(6)]
    c.execute("INSERT OR REPLACE INTO tenant_settings (company_id, key, value) VALUES (?, 'embedding_api_key', 'cokey')", (CO,))
    c.commit()
    # only this company's people: other tests share the database
    monkeypatch.setattr(srv, '_reconcile_missing_embeddings', lambda conn, cap: [srv.queue_embedding_job(i, conn) for i in ids])
    monkeypatch.setattr(srv, '_backfill_mandate_jd', lambda *a: 0)
    monkeypatch.setattr(srv, '_embed_cfg', lambda k: {'embed_interval_ms': 0}.get(k, srv._EMBED_CFG_DEFAULTS[k]))
    calls = []
    monkeypatch.setattr(requests, 'post', lambda *a, **k: calls.append(1) or _Resp(402))
    eg._blocked.clear()
    _worker(srv, monkeypatch, 80)
    jobs = c.execute('SELECT status, retry_count FROM embedding_jobs').fetchall()
    assert len(calls) == 1                                       # one probe, not 6 people x 6 tries
    assert len(jobs) == 6 and {(j[0], j[1]) for j in jobs} == {('retrying', 0)}   # waiting, nothing used up
    # somebody pays; the next user action works and wakes the queue
    monkeypatch.setattr(requests, 'post', lambda *a, **k: _Resp(200))
    monkeypatch.setattr(eg, 'PAUSE_USER', -1)
    with srv.tenant_pin(CO):
        assert srv.embed_one('hello')
    _worker(srv, monkeypatch, 80)
    q = ','.join('?' * len(ids))
    assert c.execute(f"SELECT COUNT(*) FROM candidates WHERE id IN ({q}) AND embedding_status='completed'", ids).fetchone()[0] == 6
    c.execute(f'DELETE FROM candidates WHERE id IN ({q})', ids)
    c.execute('DELETE FROM embedding_jobs')
    c.execute("DELETE FROM tenant_settings WHERE company_id=? AND key='embedding_api_key'", (CO,))
    c.commit(); c.close()


def test_d_failed_jd_embed_keeps_old_vector(srv, monkeypatch):
    c = srv.get_db()
    m = c.execute('SELECT * FROM mandates WHERE id=?', (MID,)).fetchone()
    old = c.execute('SELECT embedding_vec FROM mandate_vectors WHERE mandate_id=?', (MID,)).fetchone()[0]
    monkeypatch.setattr(srv, '_embed_texts', lambda t: None)
    srv.embed_mandate_jd(c, m, 'k')
    now = c.execute('SELECT embedding_vec FROM mandate_vectors WHERE mandate_id=?', (MID,)).fetchone()[0]
    c.execute("UPDATE mandate_vectors SET embedding_vec=?, status='completed' WHERE mandate_id=?", (old, MID))
    c.commit(); c.close()
    assert now == old


def test_c01_matching_works_without_ai(srv, monkeypatch):
    monkeypatch.setattr(srv, '_embed_texts', lambda t: None)
    monkeypatch.setattr(srv, '_mandate_jd_vector', lambda conn, mid: None)
    assert get(srv)['results']


def test_c01_message_says_why_and_old_vector_is_used(srv, monkeypatch):
    from modules import embed_guard as eg
    monkeypatch.setattr(srv, '_embed_texts', lambda t: None)
    monkeypatch.setattr(srv, '_LAST_EMBED_ERROR', E402)
    real = srv.get_setting
    monkeypatch.setattr(srv, 'get_setting', lambda k, d='': 'k' if k == 'embedding_api_key' else real(k, d))
    c = srv.get_db()
    c.execute("UPDATE mandate_vectors SET status='pending' WHERE mandate_id=?", (MID,))    # the JD was edited
    c.commit()
    r = get(srv)
    c.execute("UPDATE mandate_vectors SET status='completed' WHERE mandate_id=?", (MID,)); c.commit(); c.close()
    assert 'Jina balance is finished' in r['ai_search']['message'] and 'earlier version' in r['ai_search']['message']
    assert r['ai_search']['on'] and next(x for x in r['results'] if x['id'] == P_VEC)['vector_score'] == 100
    assert eg.off_message('HTTP 500', 'https://generativelanguage.googleapis.com/x').startswith('AI search is off: Google did not')


def test_e_new_vector_size_does_not_empty_the_list(srv, monkeypatch):
    monkeypatch.setattr(srv, '_mandate_jd_vector', lambda conn, mid: [1.0, 0.0, 0.0, 0.0])
    assert get(srv)['results']


@todo('F: vectors are stamped "jina" whatever model made them')
def test_f_model_stamp_follows_settings(srv, monkeypatch):
    real = srv.get_setting
    monkeypatch.setattr(srv, 'get_setting', lambda k, d='': 'gemini-embedding-2' if k == 'embedding_model' else real(k, d))
    c = srv.get_db()
    srv._record_embedding(c, P_VEC, 'completed', vec=[1.0, 0.0, 0.0], txt='x')
    got = c.execute('SELECT embedding_model FROM candidates WHERE id=?', (P_VEC,)).fetchone()[0]
    c.close()
    assert got == 'gemini-embedding-2'


def test_g_jd_backfill_uses_company_key(srv, monkeypatch):
    calls = []
    monkeypatch.setattr(srv, 'embed_mandate_jd', lambda conn, m, key: calls.append(m['id']))
    c = srv.get_db()
    c.execute("INSERT OR REPLACE INTO tenant_settings (company_id, key, value) VALUES (?, 'embedding_api_key', 'cokey')", (CO,))
    c.commit()
    srv._backfill_mandate_jd(c, 50, '')          # what the worker passes when only companies have keys
    c.execute("DELETE FROM tenant_settings WHERE company_id=? AND key='embedding_api_key'", (CO,))
    c.commit(); c.close()
    assert calls


# ══ owner's decisions ════════════════════════════════════════════════════
def test_groups_of_the_test_set_come_out_in_order():
    r = ranking()
    order = [g for _l, g, x in r if not x['out_of_range']]
    assert order[:4] == ['ideal'] * 4
    last_sales = max(i for i, g in enumerate(order) if g in ('ideal', 'acceptable'))
    first_near = min(i for i, g in enumerate(order) if g == 'nearby')
    assert last_sales < first_near
    out = {g for _l, g, x in r if x['out_of_range']}
    assert out == {'wrong function', 'client employee', 'over budget >20%'}
    for _l, g, x in r:
        assert x['why']
        if g == 'nearby':
            assert any('nearby function' in f for f in x['flags'])
        if g == 'incomplete':
            assert 'check details' in x['flags']


def test_over_budget_people_are_offered_not_mixed_in():
    r = run(person(ctc_current=24))
    assert r['out_of_range'] and r['over_budget_fit']
    mr.include_over_budget(r)
    assert not r['out_of_range'] and r['score'] > 60 and 'over budget' in r['flags']
    wrong = run(person(ctc_current=24, designation='Production Manager'))
    assert not wrong['over_budget_fit']                       # over budget is not the only problem


def test_client_group_stays_visible_client_itself_does_not():
    bd = dict(BREAKDOWN, companies={'target': ['Schneider Electric India'],
                                    'avoid': ['Acme Switchgear', 'Schneider Electric India Pvt. Ltd. (client entity)']})
    r = run(person(company='Schneider Electric'), spec(breakdown=bd))
    assert not r['out_of_range'] and "client's group: check" in r['flags']
    assert run(person(company='Acme Switchgear'), spec(breakdown=bd))['out_of_range']


def test_production_job_has_quality_as_nearby():
    s = spec({'role': 'Production Manager'})
    assert run(person(designation='Production Engineer'), s)['function_match'] == 'same'
    assert run(person(designation='Quality Manager'), s)['function_match'] == 'nearby'
    assert run(person(designation='Sales Manager'), s)['out_of_range']


def test_unclear_title_is_read_from_the_profile_and_never_a_hard_miss():
    r = run(person(designation='Assistant Manager', key_skills='["LV Switchgear Sales", "Channel Sales"]'))
    assert r['function_match'] == 'same' and r['tier'] == 0
    d = run(person(designation='Senior Engineer', key_skills='["Panel Design", "Layout Design"]'))
    assert d['function_match'] == 'other' and not d['out_of_range'] and d['tier'] == 1


def test_people_without_vector_follow_the_recruiter_scope(srv):
    """Everybody is listed now, so the scope must hold for people without a vector too."""
    c = srv.get_db(); now = srv.ts()
    c.execute("INSERT OR REPLACE INTO users (id, username, password_hash, display_name, role, status, company_id, "
              "is_company_admin, created_at) VALUES (9702,'ma_rec','x','r','user','approved',?,0,?)", (CO, now))
    c.execute("INSERT OR IGNORE INTO mandate_assignees (company_id, mandate_id, user_id, is_primary, added_by, added_at, "
              "is_active) VALUES (?,?,9702,1,9702,?,1)", (CO, MID, now))
    c.commit(); c.close()
    a = srv.app.test_client()
    with a.session_transaction() as s:
        s['user_id'] = 9702
    r = a.get(f'/api/match/mandate/{MID}/candidates?show_out=1').get_json()
    assert r['ok'] and not {P_VEC, P_NOVEC, P_REJ} & {x['id'] for x in r['results']}


if __name__ == '__main__':
    for i, (lab, grp, x) in enumerate(ranking(), 1):
        p = x['parts']
        print('| %d | %s | %s | %.1f | %s | %s |' % (i, lab, grp, x['score'], '/'.join(
            '?' if p[k] is None else str(p[k]) for k in ('function', 'skills', 'role', 'company', 'title', 'exp', 'location', 'ctc')),
            '; '.join(x['why_out'] or x['flags'])))
