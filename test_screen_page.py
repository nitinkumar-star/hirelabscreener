"""
Screen Naukri Page — modules/screen_page.py, screen-page.js, #screen in index.html

  * card fields read in code (name, exp, CTC, location, company/title, education ...)
  * POST /api/screen-page: login, empty text, bad / missing / foreign mandate,
    recruiter not on the mandate, freelancer, no AI key
  * the background job: 202 + poll, SHORTLIST/MAYBE/SKIP rows, "already in ATS"
    with mandate, stage and date, counts, warnings
  * a job is visible only to the user (and company) that started it
  * identical verdicts to the extension's two routes (/api/assistant/split +
    /api/extension/screen) on the same page
  * the old extension routes still answer exactly as before
  * an AI failure ends the job with an error text

Run:   pytest test_screen_page.py -q
Real server.py, real migrations, real access guards. The AI is a fake.
"""
import os
import sys
import json
import time
import tempfile

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

CO, OTHER = 9781, 9782
ADMIN, REC, OADMIN, FL, ADMIN2 = 978101, 978102, 978201, 978103, 978104
M_A, M_O = 9781001, 9782001
CAND = 9781501

CARDS = [
    ('Amit Kumar', 'Amit Kumar\nSave\n6y 2m  ₹ 9 Lacs  Noida\nCurrent: Solar Sales Engineer at ABB India\n'
                   'Previous: Engineer at Havells\nEducation: B.Tech Electrical\nKey skills: Solar, MCB, MCCB\n'
                   'Pref. Location: Noida, Delhi\nPhone 9811122334'),
    ('Bina Rao', 'Bina Rao\n5y 0m  ₹ 8 Lacs  Pune\nCurrent: Civil Site Engineer at Some Builders\n'
                 'Education: Diploma Civil\nKey skills: Concrete, Shuttering'),
    ('Chetan Singh', 'Chetan Singh\n7y 0m  ₹ 11 Lacs  Delhi\nCurrent: Electrical Sales Manager at Polycab\n'
                     'Key skills: LV panels, Cables'),
]
PAGE = ('Naukri Resdex | Search results\nFilters\nExperience\nLocation\n\n'
        + '\n\n'.join(t for _, t in CARDS) + '\n\nPage 1 of 3\nFooter links')


class FakeResp:
    def __init__(self, obj, status=200):
        self.status_code = status
        self._obj = obj
        self.text = json.dumps(obj)

    def json(self):
        return {'choices': [{'message': {'content': json.dumps(self._obj)}}], 'usage': {}}


def fake_ai(payload):
    """Split: find the cards by their names in the numbered lines.
    Screen: rubric answers derived from the card text (solar -> strong,
    civil -> wrong role, otherwise middle)."""
    system = payload['messages'][0]['content']
    user = payload['messages'][-1]['content']
    if 'SEARCH RESULTS page' in system and 'line number' in system:
        lines = {}
        for l in user.split('\n'):
            if '| ' in l:
                n, txt = l.split('| ', 1)
                lines[int(n)] = txt
        names = [n for n, _ in CARDS]
        starts = sorted((i, t) for i, t in lines.items() if t.strip() in names)
        out = []
        for k, (i, t) in enumerate(starts):
            end = starts[k + 1][0] - 1 if k + 1 < len(starts) else max(lines)
            out.append({'name': t.strip(), 'start': i, 'end': end})
        return {'profiles': out}
    res = []
    for block in user.split('[key: ')[1:]:
        key = block.split(']')[0]
        low = block.lower()
        if 'solar' in low:
            it = {'role_fit': 4, 'domain_fit': 4, 'core_fit': 3}
        elif 'civil' in low:
            it = {'role_fit': 0, 'domain_fit': 1, 'core_fit': 0}
        else:
            it = {'role_fit': 3, 'domain_fit': 2, 'core_fit': 1}
        it.update({'key': key, 'rule_break': '', 'budget_ok_by_rule': False, 'reason': 'reason for ' + key,
                   'flags': []})
        res.append(it)
    return {'results': res}


@pytest.fixture(scope='module')
def srv():
    os.environ.setdefault('DATA_DIR', tempfile.mkdtemp(prefix='screenpage_'))
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        import server
    server.app.config['TESTING'] = True
    conn = server.get_db(); c = conn.cursor(); now = server.ts()

    def ins(t, **kw):
        c.execute(f"INSERT OR REPLACE INTO {t} ({','.join(kw)}) VALUES ({','.join('?' * len(kw))})", list(kw.values()))

    ins('companies', id=CO, name='Screen Page Co', status='active', created_at=now)
    ins('companies', id=OTHER, name='Other Agency', status='active', created_at=now)
    for uid, un, co, adm, role in ((ADMIN, 'sp_admin', CO, 1, 'user'), (REC, 'sp_rec', CO, 0, 'user'),
                                   (OADMIN, 'sp_other', OTHER, 1, 'user'), (FL, 'sp_fl', CO, 0, 'freelancer_sourcer'),
                                   (ADMIN2, 'sp_admin2', CO, 1, 'user')):
        ins('users', id=uid, username=un, password_hash='x', display_name=un, role=role, status='approved',
            company_id=co, is_company_admin=adm, created_at=now)
    for mid, role, who, co in ((M_A, 'Solar Sales Engineer', ADMIN, CO), (M_O, 'Other Job', OADMIN, OTHER)):
        ins('mandates', id=mid, role=role, client='Client ' + str(mid), status='active', owner_id=co,
            assigned_user_id=who, created_at=now, jd=role + ' — sells solar and LV products', ctc_min=6, ctc_max=14,
            exp_min=4, exp_max=10, location='Noida, Delhi')
    ins('candidates', id=CAND, name='Amit Kumar', company='ABB India', designation='Sales Engineer',
        mandate_id=M_A, owner_id=CO, stage='Screening', created_at='2026-11-20T10:00:00')
    conn.commit(); conn.close()
    yield server


@pytest.fixture
def ai(srv, monkeypatch):
    from modules import naukri_screen as ns, job_profile
    calls = {'n': 0, 'fail': False}

    def fake_call(key, payload, timeout=60, endpoint='deepseek'):
        calls['n'] += 1
        if calls['fail']:
            raise RuntimeError('AI down')
        return FakeResp(fake_ai(payload))
    monkeypatch.setattr(srv, 'call_deepseek', fake_call)
    monkeypatch.setattr(ns, '_deepseek_key', lambda core: 'test-key')
    monkeypatch.setattr(job_profile, 'ensure', lambda conn, core, m, create=True: {
        'profile': {'limits': {'locations': ['Noida', 'Delhi']},
                    'companies': {'target': ['ABB'], 'ok': ['Polycab'], 'avoid': []}}})
    ns._rl.clear()
    return calls


def cl(server, uid):
    c = server.app.test_client()
    with c.session_transaction() as s:
        s['user_id'] = uid
    return c


def run_job(c, mid=M_A, text=PAGE):
    r = c.post('/api/screen-page', json={'mandate_id': mid, 'page_text': text})
    assert r.status_code == 202, r.get_json()
    jid = r.get_json()['job_id']
    for _ in range(200):
        j = c.get('/api/screen-page/' + jid).get_json()
        if j['status'] != 'running':
            return jid, j
        time.sleep(0.05)
    raise AssertionError('job did not finish')


# ── card fields (pure) ─────────────────────────────────────────────────────
def test_card_fields_labelled_lines(srv):
    from modules.screen_page import card_fields
    f = card_fields(CARDS[0][1])
    assert f['name'] == 'Amit Kumar' and f['experience'] == 6.2 and f['ctc'] == 9.0
    assert f['location'] == 'Noida'
    assert (f['current_title'], f['current_company']) == ('Solar Sales Engineer', 'ABB India')
    assert f['previous'] == 'Engineer at Havells' and f['education'] == 'B.Tech Electrical'
    assert f['preferred_locations'] == ['Noida', 'Delhi'] and f['key_skills'] == ['Solar', 'MCB', 'MCCB']


def test_card_fields_naukri_copy_layout(srv):
    from modules.screen_page import card_fields
    t = ("Tharadevi S G\nSave\n9y\n₹ 6.50 Lacs (expects: ₹ 7.50 Lacs)\nBengaluru\nCurrent\n"
         "Executive Sales Engineer at Convergent Technologies india pvt ltd since Feb '18\n15 Days or less\n"
         "Education\nB.E Electrical\nPref. Locations\nBengaluru, Chennai\nKey Skills\nCable sales, Automation")
    f = card_fields(t)
    assert f['experience'] == 9.0 and f['ctc'] == 6.5 and f['expected_ctc'] == 7.5 and f['notice'] == 15
    assert f['location'] == 'Bengaluru'
    assert f['current_company'] == 'Convergent Technologies india pvt ltd'
    assert f['education'] == 'B.E Electrical' and f['preferred_locations'] == ['Bengaluru', 'Chennai']
    assert f['key_skills'] == ['Cable sales', 'Automation']


def test_card_fields_missing_stays_blank(srv):
    from modules.screen_page import card_fields
    f = card_fields('Just A Name\nsomething short')
    assert f['experience'] is None and f['ctc'] is None and f['current_company'] == '' and f['key_skills'] == []


# ── input checks ───────────────────────────────────────────────────────────
def test_login_required(srv, ai):
    r = srv.app.test_client().post('/api/screen-page', json={'mandate_id': M_A, 'page_text': PAGE})
    assert r.status_code == 401


def test_empty_text(srv, ai):
    c = cl(srv, ADMIN)
    for t in ('', '   ', 'too short'):
        r = c.post('/api/screen-page', json={'mandate_id': M_A, 'page_text': t})
        assert r.status_code == 400 and 'Paste' in r.get_json()['error']
    assert ai['n'] == 0


def test_bad_mandate_id(srv, ai):
    c = cl(srv, ADMIN)
    assert c.post('/api/screen-page', json={'page_text': PAGE}).status_code == 400
    assert c.post('/api/screen-page', json={'mandate_id': 'abc', 'page_text': PAGE}).status_code == 400
    assert c.post('/api/screen-page', json={'mandate_id': 99999999, 'page_text': PAGE}).status_code == 404
    assert ai['n'] == 0


def test_other_tenants_mandate_refused(srv, ai):
    r = cl(srv, ADMIN).post('/api/screen-page', json={'mandate_id': M_O, 'page_text': PAGE})
    assert r.status_code == 404
    r = cl(srv, OADMIN).post('/api/screen-page', json={'mandate_id': M_A, 'page_text': PAGE})
    assert r.status_code == 404
    assert ai['n'] == 0


def test_recruiter_not_on_mandate_refused(srv, ai):
    r = cl(srv, REC).post('/api/screen-page', json={'mandate_id': M_A, 'page_text': PAGE})
    assert r.status_code in (403, 404)
    assert ai['n'] == 0


def test_freelancer_refused(srv, ai):
    r = cl(srv, FL).post('/api/screen-page', json={'mandate_id': M_A, 'page_text': PAGE})
    assert r.status_code == 403


def test_no_ai_key(srv, ai, monkeypatch):
    from modules import naukri_screen as ns
    monkeypatch.setattr(ns, '_deepseek_key', lambda core: '')
    r = cl(srv, ADMIN).post('/api/screen-page', json={'mandate_id': M_A, 'page_text': PAGE})
    assert r.status_code == 400 and r.get_json()['kind'] == 'nokey'


# ── the job ────────────────────────────────────────────────────────────────
def test_full_job(srv, ai):
    jid, j = run_job(cl(srv, ADMIN))
    assert j['status'] == 'done' and j['error'] == ''
    assert j['total'] == 3 and j['done'] == 3 and len(j['rows']) == 3
    rows = {r['name']: r for r in j['rows']}
    assert [r['n'] for r in j['rows']] == [1, 2, 3]
    assert rows['Amit Kumar']['verdict'] == 'SHORTLIST' and rows['Amit Kumar']['verdict_raw'] == 'open'
    assert rows['Bina Rao']['verdict'] == 'SKIP'
    assert rows['Chetan Singh']['verdict'] in ('MAYBE', 'SHORTLIST', 'SKIP')
    a = rows['Amit Kumar']
    assert a['experience'] == 6.2 and a['ctc'] == 9.0 and a['location'] == 'Noida'
    assert a['current_company'] == 'ABB India' and a['current_title'] == 'Solar Sales Engineer'
    assert '9811122334' not in json.dumps(j)                        # phone removed
    assert a['ats']['exists'] is True
    m = a['ats']['matches'][0]
    assert m['mandate_id'] == M_A and m['stage'] == 'Screening' and m['date'] == '2026-11-20'
    assert m['where'] == 'this_job'
    assert not a['reason'].startswith('⚠')                     # ATS info has its own column
    assert rows['Bina Rao']['ats']['exists'] is False and rows['Bina Rao']['ats']['matches'] == []
    c = j['counts']
    assert c['SHORTLIST'] + c['MAYBE'] + c['SKIP'] + c['UNKNOWN'] == 3 and c['in_ats'] == 1
    assert j['mandate']['id'] == M_A


def test_job_only_for_its_owner(srv, ai):
    jid, _ = run_job(cl(srv, ADMIN))
    assert cl(srv, ADMIN2).get('/api/screen-page/' + jid).status_code == 404   # same company, other user
    assert cl(srv, OADMIN).get('/api/screen-page/' + jid).status_code == 404   # other company
    assert cl(srv, ADMIN).get('/api/screen-page/sp-nope').status_code == 404
    assert srv.app.test_client().get('/api/screen-page/' + jid).status_code == 401


def test_ai_failure_ends_job_with_error(srv, ai):
    ai['fail'] = True
    _, j = run_job(cl(srv, ADMIN))
    assert j['status'] == 'error' and j['error'] and j['rows'] == []


def test_same_verdicts_as_extension(srv, ai):
    c = cl(srv, ADMIN)
    _, j = run_job(c)
    sp = c.post('/api/assistant/split', json={'text': PAGE}).get_json()
    assert sp['ok'] and sp['count'] == 3
    ex = c.post('/api/extension/screen', json={'mandate_id': M_A, 'profiles': sp['profiles']}).get_json()
    assert ex['ok']
    by_key = {r['key']: r for r in ex['results']}
    for row in j['rows']:
        e = by_key[row['key']]
        assert row['verdict_raw'] == e['verdict'] and row['score'] == e['score']
    assert ex['duplicates'] == 1                                     # extension reply unchanged in shape
    assert set(ex) >= {'ok', 'results', 'rules_used', 'duplicates', 'mandate_role', 'mandate_client',
                       'analysis_id', 'export_url'}


def test_extension_routes_keep_their_errors(srv, ai, monkeypatch):
    c = cl(srv, ADMIN)
    assert c.post('/api/extension/screen', json={'mandate_id': M_A, 'profiles': []}).status_code == 400
    r = c.post('/api/assistant/split', json={'text': 'short'})
    assert r.status_code == 400 and 'Paste' in r.get_json()['error']
    from modules import naukri_screen as ns
    monkeypatch.setattr(ns, '_deepseek_key', lambda core: '')
    r = c.post('/api/assistant/split', json={'text': PAGE})
    assert r.status_code == 400 and r.get_json()['kind'] == 'nokey'
    r = c.post('/api/extension/screen', json={'mandate_id': M_A, 'profiles': [{'key': 'a', 'text': CARDS[0][1]}]})
    assert r.status_code == 400 and 'not set up' in r.get_json()['error']


# ── page ───────────────────────────────────────────────────────────────────
def test_page_script_and_markup(srv):
    r = srv.app.test_client().get('/screen-page.js')
    assert r.status_code == 200 and 'javascript' in r.content_type
    js = r.get_data(as_text=True)
    for ident in ('screen-input', 'screen-mandate', 'screen-run', 'screen-results', 'screen-status',
                  'data-verdict', 'data-name'):
        assert ident in js
    assert 'alert(' not in js and 'confirm(' not in js
    html = open(os.path.join(ROOT, 'index.html'), encoding='utf-8').read()
    assert '<script src="/screen-page.js" defer></script>' in html
    assert 'id="screen-view"' in html and "['screen-view','screen']" in html and 'id="sb-screen"' in html
