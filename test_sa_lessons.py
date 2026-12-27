"""
Screening Agent, Wave 3A (modules/sa_lessons.py, sa_reasons.py). Made-up people only.
Run:   pytest test_sa_lessons.py -q
"""
import json

import pytest

import test_sa_check as T
from test_ra_pack import breakdown, family
from test_ra_search import ADMIN, CO, FREE, J1, J2, OADMIN, RIYA, card, cl, ok, ready, srv  # noqa: F401 (srv is a fixture)
from test_sa_check import add, q, screen

L = '/api/sa/lessons'
J3 = 946109


@pytest.fixture(autouse=True)
def fresh(srv):
    T.fresh.__wrapped__(srv) if hasattr(T.fresh, '__wrapped__') else T.fresh.__pytest_wrapped__.obj(srv)
    for t in ('sa_lessons', 'sa_lesson_proof', 'sa_lesson_log', 'sa_lesson_places', 'stage_history'):
        q(srv, 'DELETE FROM ' + t)
    q(srv, 'DELETE FROM candidates WHERE owner_id=?', CO)
    q(srv, "UPDATE mandates SET client='Demo Client', status='active' WHERE owner_id=?", CO)
    q(srv, "UPDATE mandates SET client='Second Client' WHERE id=?", J2)
    q(srv, "INSERT OR REPLACE INTO mandates (id, role, client, status, owner_id, created_at) VALUES (?,'LV Sales Head','DEMO CLIENT Pvt Ltd','active',?,'2026-11-01')", J3, CO)


def moved(srv, name, company='Small Panels', stage='Client Rejected on Paper', code='technical_depth', detail='', mid=J1, at=None, by=RIYA, **kw):
    from modules.shared import ts
    at = at or ts()
    cid = add(srv, name, company, mid=mid, stage=stage, **kw)
    q(srv, "INSERT INTO stage_history (candidate_id, from_stage, to_stage, note, created_at) VALUES (?,'Screening',?,'',?)", cid, stage, at)
    q(srv, 'UPDATE stage_history SET actor_id=? WHERE candidate_id=?', by, cid)
    if code:
        q(srv, 'INSERT INTO candidate_reasons (owner_id, candidate_id, mandate_id, stage, reason_code, detail, created_at) VALUES (?,?,?,?,?,?,?)', CO, cid, mid, stage, code, detail, at)
    return cid


def three(srv, **kw):
    return [moved(srv, n, **kw) for n in ('Asha Rao', 'Bharat Nair', 'Chitra Joshi')]


def body(cids, **kw):
    return dict(dict(mandate_id=J1, level='client', about='company', verdict='bad', names=['Small Panels'], seen='3 of 3 people from small panel makers were rejected for technical depth',
                     suggestion='Move small panel makers to doubtful', candidate_ids=cids, via='claude'), **kw)


def say(srv, cids, **kw):
    return cl(srv).post(L, json=body(cids, **kw))


def no(r, text, code=409):
    j = r.get_json()
    assert r.status_code == code and text in j['error'], j


def approved(srv, cids, **kw):
    i = ok(say(srv, cids, **kw))['lesson']['id']
    ok(cl(srv).post('%s/%d/approve' % (L, i), json={}))
    return i


def pack(srv, mid=J1):
    return ok(cl(srv).get('/api/ra/mandate/%d/pack' % mid))


# ── the safety checks ─────────────────────────────────────────────────────
def test_two_people_are_refused(srv):
    a = three(srv)
    no(say(srv, a[:2]), 'at least 3 different people as proof, this one has 2')
    assert not q(srv, 'SELECT * FROM sa_lessons')
    x = ok(say(srv, a))['lesson']
    assert (x['lesson'], x['status'], x['for'], x['applies_to']) == ('L-001', 'Suggested', 'RA', 'Client: Demo Client') and 'name' not in x['proof'][0]


def test_the_same_person_twice_counts_once(srv):
    a = three(srv)[:2]
    no(say(srv, a + [moved(srv, 'ASHA RAO', company='Small Panels Pvt Ltd', mid=J3)]), 'this one has 2')
    q(srv, "UPDATE candidates SET phone='+91 55500 00001' WHERE id=?", a[1])
    no(say(srv, a + [moved(srv, 'B Nair', phone='5550000001')]), 'this one has 2')


def test_every_rejected_person_needs_a_reason(srv):
    a = three(srv)
    b = moved(srv, 'Dev Pillai', code='')
    no(say(srv, a + [b]), '%d: rejected, but no reason is written' % b)
    c = moved(srv, 'Esha Das', code='other')
    no(say(srv, a + [c]), 'no reason is written')
    no(say(srv, a + [add(srv, 'Farid Shah', 'Small Panels')]), 'no result yet')


@pytest.mark.parametrize('stage,code', [('Client Rejected on Paper', 'ctc_high'), ('Client Rejected on Paper', 'notice_long'), ('Client Rejected on Paper', 'position_on_hold'),
                                        ('Not Interested', 'ctc_gap'), ('Not Interested', 'notice_period'), ('Not Interested', 'counter_offer'), ('Not Suitable', 'location')])
def test_pay_notice_and_hold_say_nothing_about_a_company_or_title(srv, stage, code):
    a = three(srv)[:2] + [moved(srv, 'Dev Pillai', stage=stage, code=code)]
    no(say(srv, a), 'says nothing about the company or title')
    no(say(srv, a, about='title', names=['Sales Manager']), 'says nothing about the company or title')
    no(say(srv, a, about='cards', verdict='', names=[], suggestion='Skip people of Small Panels'), 'says nothing about the company or title')      # the same thing under another heading
    ok(say(srv, a, about='cards', verdict='', names=[], seen='Pay was often too high', suggestion='Maybe at most when pay is above the budget'))


def test_a_lesson_stays_with_its_client(srv):
    a = three(srv)[:2]
    no(say(srv, a + [moved(srv, 'Dev Pillai', mid=J2)]), 'a lesson from one client stays with that client')
    ok(say(srv, a + [moved(srv, 'Esha Das', mid=J3)]))                                 # another job of the same client, other spelling
    no(say(srv, a + [moved(srv, 'Farid Shah', mid=J3)], level='position'), 'not on this position')


def test_a_family_lesson_needs_two_clients(srv):
    a = three(srv)
    no(say(srv, a, level='family'), 'no family yet')
    family(srv, J1, J2)
    no(say(srv, a, level='family'), 'at least 2 clients')
    x = ok(say(srv, a + [moved(srv, 'Dev Pillai', mid=J2)], level='family'))['lesson']
    assert x['applies_to'] == 'Family: LV Sales'


def test_the_proof_must_be_about_what_the_lesson_says(srv):
    a = three(srv)
    no(say(srv, a, names=['Other Works']), 'does not work at a company named')
    no(say(srv, a, names=['Small Panels', 'Other Works']), 'no person in the proof works at Other Works')
    no(say(srv, a, about='title', names=['Plant Head']), 'does not have a title named')
    no(say(srv, a, verdict='good'), 'says the opposite')
    no(say(srv, [moved(srv, n, stage='Interview Inprocess', code='') for n in ('Dev Pillai', 'Esha Das', 'Farid Shah')]), 'says the opposite')
    no(say(srv, a, seen='Asha Rao and others were rejected'), 'Leave names of people out', 400)
    no(say(srv, a, seen='All females were rejected here'), 'about the job only', 400)
    no(say(srv, a, seen='Rejected, call 98' + '76543210'), 'phone numbers', 400)
    no(say(srv, a + [999999]), 'not found in the ATS')


def test_a_string_lesson_needs_people_of_that_string(srv):
    s = ready(srv)
    n = ['Asha Rao', 'Bharat Nair', 'Chitra Joshi']
    screen(srv, [(card(x, 'Small Panels'), 'open', 75) for x in n], sid=s['id'])
    a = three(srv)
    no(say(srv, a + [moved(srv, 'Dev Pillai')], about='string', names=[s['number']]), 'not linked to a string')
    x = ok(say(srv, a, about='string', names=[s['number']]))['lesson']
    assert x['strings'] == [s['number']]
    no(say(srv, a, about='string', names=['LVS-999']), 'not found', 404)


def test_the_same_lesson_is_not_saved_twice(srv):
    a = three(srv)
    ok(say(srv, a))
    no(say(srv, a, suggestion='Something in other words'), 'already lesson L-001')


# ── approval ──────────────────────────────────────────────────────────────
def test_only_the_admin_on_the_screen_approves(srv):
    i = ok(say(srv, three(srv)))['lesson']['id']
    for u in ('%s/%d/approve', '%s/%d/reject'):
        no(cl(srv).post(u % (L, i), json={'via': 'claude'}), 'on the ATS screen', 403)
    assert cl(srv, RIYA).get(L).status_code == 403 and cl(srv, RIYA).post('%s/%d/approve' % (L, i), json={}).status_code == 403
    assert cl(srv, FREE).get(L).status_code == 403
    assert cl(srv, OADMIN).post('%s/%d/approve' % (L, i), json={}).status_code == 404 and ok(cl(srv, OADMIN).get(L + '?status=all'))['total'] == 0
    assert pack(srv)['lessons'] == [] and ok(cl(srv).get(L))['total'] == 0


def test_approved_shows_for_ra_on_this_clients_jobs_only(srv):
    family(srv, J1, J2, J3)
    i = approved(srv, three(srv))
    for m, n in ((J1, 1), (J3, 1), (J2, 0)):
        p = pack(srv, m)
        assert len(p['lessons']) == n and len(json.dumps(p, ensure_ascii=False, indent=2)) <= 8000
        assert ok(cl(srv).get(L, query_string={'mandate_id': m}))['total'] == n
    assert 'Move small panel makers to doubtful' in pack(srv)['lessons'][0]
    no(cl(srv).post('%s/%d/remove' % (L, i), json={}), 'reason', 400)
    ok(cl(srv).post('%s/%d/working' % (L, i), json={}))
    assert 'Working' in pack(srv)['lessons'][0]
    ok(cl(srv).post('%s/%d/remove' % (L, i), json={'reason': 'It did not help'}))
    assert pack(srv)['lessons'] == [] and [g['event'] for g in ok(cl(srv).get(L + '?status=Removed'))['lessons'][0]['log']] == ['suggested', 'approved', 'working', 'removed']


def test_approval_checks_the_proof_again(srv):
    a = three(srv)
    i = ok(say(srv, a))['lesson']['id']
    q(srv, "UPDATE candidates SET stage='Offered' WHERE id=?", a[0])
    no(cl(srv).post('%s/%d/approve' % (L, i), json={}), 'proof has changed')
    ok(cl(srv).post('%s/%d/reject' % (L, i), json={}))
    no(cl(srv).post('%s/%d/approve' % (L, i), json={}), 'is Removed now')


def test_many_lessons_keep_the_pack_small(srv):
    a = three(srv)
    for i in range(20):
        ok(say(srv, a, about='title', names=['Sales Manager'], level='position') if not i else say(srv, a, level='client'))
        q(srv, "UPDATE sa_lessons SET status='Approved', names=?, seen=?, suggestion=?", '["X"]', 's' * 300, 'x' * 240)
    p = pack(srv)
    assert p['lessons'][-1].endswith('read them with sa_read_lessons.') and sum(map(len, p['lessons'])) < 2200 and len(json.dumps(p, ensure_ascii=False, indent=2)) <= 8000


def test_the_pack_opens_when_lessons_fail(srv, monkeypatch):
    from modules import sa_lessons
    monkeypatch.setattr(sa_lessons, 'for_pack', lambda *a: 1 / 0)
    assert pack(srv)['lessons'] == ['The lessons could not be read. Tell the user.']


# ── the prepared change ───────────────────────────────────────────────────
def note(srv, mid=J1):
    return ok(cl(srv).get('/api/ra/mandate/%d/note' % mid))


def test_a_company_lesson_becomes_a_draft_of_the_note(srv):
    n = ok(cl(srv).post('/api/ra/mandate/%d/note' % J1, json={'understanding': 'Keep me', 'companies': {'target': [{'name': 'Small Panels Pvt Ltd'}], 'avoid': ['Never Works']}}))['draft']['id']
    ok(cl(srv).post('/api/ra/notes/%d/approve' % n, json={}))
    i = approved(srv, three(srv))
    u = '%s/%d/change' % (L, i)
    d = ok(cl(srv).get(u))
    assert d['place'] == 'note' and d['lines'] == ['Small Panels: from Target to Doubtful'] and {j['id'] for j in d['jobs']} == {J1, J3} and note(srv)['draft'] is None
    no(cl(srv).post(u, json={'mandate_id': J1, 'via': 'claude'}), 'on the ATS screen', 403)
    no(cl(srv).post(u, json={'mandate_id': J2}), 'belongs to')
    ok(cl(srv).post(u, json={'mandate_id': J1}))
    x = note(srv)
    c = x['draft']['note']['companies']
    assert c['target'] == [] and c['doubtful'][0]['proof'].startswith('L-001: ') and c['avoid'][0]['name'] == 'Never Works' and x['draft']['note']['understanding'] == 'Keep me'
    assert x['approved']['note']['companies']['target']                                   # the note in use did not change
    no(cl(srv).post(u, json={'mandate_id': J1}), 'may already be there')
    ok(cl(srv).post(u, json={'mandate_id': J3}))


def test_a_good_company_never_leaves_the_avoid_list(srv):
    ok(cl(srv).post('/api/ra/mandate/%d/note' % J1, json={'companies': {'avoid': ['Small Panels']}}))
    i = approved(srv, three(srv, stage='Interview Inprocess', code=''), verdict='good', suggestion='Search small panel makers more')
    d = ok(cl(srv).get('%s/%d/change?mandate_id=%d' % (L, i, J1)))
    assert d['lines'] == ['Small Panels: stays in Avoid'] and not d['can_save']
    no(cl(srv).post('%s/%d/change' % (L, i), json={'mandate_id': J1}), 'already says this')
    ok(cl(srv).post('%s/%d/change' % (L, i), json={'skip': True}))
    assert ok(cl(srv).get('/api/sa/desk'))['changes'] == []


def test_a_cards_lesson_becomes_a_suggested_rule(srv):
    i = approved(srv, three(srv), about='cards', verdict='', names=[], level='position', suggestion='Skip people whose only work is panel assembly')
    d = ok(cl(srv).post('%s/%d/change' % (L, i), json={'mandate_id': J1}))
    r = q(srv, 'SELECT level, mandate_id, text, status, reason FROM ra_rules WHERE company_id=?', CO)
    assert d['place'] == 'rule' and [tuple(x) for x in r] == [('position', J1, 'Skip people whose only work is panel assembly', 'suggested', 'L-001: ' + body([])['seen'])]
    assert not q(srv, 'SELECT * FROM ext_screen_rules WHERE company_id=? AND rules LIKE ?', CO, '%panel assembly%')            # the screening does not use it yet
    assert pack(srv)['lessons'] == []


def test_a_family_lesson_changes_the_coverage_sheet(srv):
    fid = family(srv, J1, J2)
    i = approved(srv, three(srv) + [moved(srv, 'Dev Pillai', mid=J2)], level='family')
    d = ok(cl(srv).get('%s/%d/change' % (L, i)))
    assert d['place'] == 'coverage' and d['jobs'] == []
    ok(cl(srv).post('%s/%d/change' % (L, i), json={}))
    r = q(srv, 'SELECT hidden, note FROM ra_coverage WHERE family_id=?', fid)
    assert r[0]['hidden'] == 1 and r[0]['note'].startswith('L-001: ')
    no(cl(srv).post('%s/%d/change' % (L, i), json={}), 'already done')


# ── missing reasons, stage changes, desk ──────────────────────────────────
def test_missing_reasons_by_job_and_recruiter(srv):
    three(srv)
    a, b = moved(srv, 'Dev Pillai', code=''), moved(srv, 'Esha Das', code='', mid=J2, stage='Not Interested', by=ADMIN)
    old = moved(srv, 'Farid Shah', code='', at='2025-01-05T10:00:00')
    moved(srv, 'Gita Verma', code='', stage='Interested')
    g = lambda uid=ADMIN, **p: ok(cl(srv, uid).get('/api/sa/missing-reasons', query_string=p))
    d = g()
    assert {x['id'] for x in d['people']} == {a, b} and {x['mandate_id']: x['count'] for x in d['by_job']} == {J1: 1, J2: 1}
    assert {x['recruiter'] for x in d['by_recruiter']} == {'ra_riya', 'ra_admin'} and [x['id'] for x in g(older=1)['people']] == [old]
    assert [x['id'] for x in g(mandate_id=J2)['people']] == [b] and [x['id'] for x in g(recruiter=RIYA)['people']] == [a]
    assert [x['id'] for x in g(RIYA)['people']] == [a]                 # only the assigned job
    assert cl(srv, RIYA).get('/api/sa/missing-reasons?mandate_id=%d' % J2).status_code == 404
    assert all(cl(srv, RIYA).get('/api/sa/' + u).status_code == 403 for u in ('missing-reasons/x', 'map', 'desk', 'lessons'))
    assert cl(srv, FREE).get('/api/sa/missing-reasons').status_code == 403 and g(OADMIN)['people'] == []
    ok(cl(srv, RIYA).post('/api/candidates/%d/reasons' % a, json={'reason_code': 'technical_depth', 'client_feedback': 'Weak on ACB'}))
    assert [x['id'] for x in g()['people']] == [b]


def test_a_new_rejection_needs_a_new_reason(srv):
    a = moved(srv, 'Asha Rao', at='2026-11-01T10:00:00')
    q(srv, "INSERT INTO stage_history (candidate_id, from_stage, to_stage, note, created_at) VALUES (?,'Screening','Client Rejected on Paper','','2026-12-01T10:00:00')", a)
    q(srv, "UPDATE stage_history SET created_at='2026-12-01T10:00:00' WHERE id=(SELECT MAX(id) FROM stage_history)")
    assert [x['id'] for x in ok(cl(srv).get('/api/sa/missing-reasons'))['people']] == [a]


def test_stage_changes_with_reasons(srv):
    a, b = moved(srv, 'Asha Rao', code='ctc_high', at='2026-12-02T10:00:00'), moved(srv, 'Bharat Nair', code='', at='2026-12-03T10:00:00')
    moved(srv, 'Chitra Joshi', at='2026-11-03T10:00:00')
    g = lambda **p: cl(srv).get('/api/sa/stage-changes', query_string=p)
    d = ok(g(since='2026-12-01'))
    assert [x['candidate_id'] for x in d['changes']] == [a, b] and d['changes'][0]['reason'] == 'CTC too high' and d['changes'][0]['says_something_about_company_or_title'] is False
    assert d['changes'][1]['reason'].startswith('NO REASON') and ok(g(since='2026-12-01', mandate_id=J2))['total'] == 0
    assert g().status_code == 400 and cl(srv, RIYA).get('/api/sa/stage-changes?since=2026-12-01').status_code == 403


def test_desk_shows_what_waits(srv):
    gid = screen(srv, [(card('Hari Iyer', 'Any Co'), 'skip', 41)])
    ok(cl(srv).post('/api/sa/screening/%d/checks' % gid, json={'items': [{'n': 1, 'name': 'Hari Iyer', 'opinion': 'wrong_skip', 'reason': 'Sells MCCB to dealers'}]}))
    i = ok(say(srv, three(srv)))['lesson']['id']
    d = ok(cl(srv).get('/api/sa/desk'))
    assert [x['id'] for x in d['lessons']] == [i] and d['wrong_skips'] == [{'mandate_id': J1, 'job': 'LV Sales Manager, Demo Client', 'count': 1}] and d['missing_reasons'] == 0
    ok(cl(srv).post('%s/%d/approve' % (L, i), json={}))
    d = ok(cl(srv).get('/api/sa/desk'))
    assert d['lessons'] == [] and [x['id'] for x in d['changes']] == [i]
    assert cl(srv, RIYA).get('/api/sa/desk').status_code == 403


def test_lessons_hold_no_data_of_people(srv):
    approved(srv, three(srv))
    for t in ('sa_lessons', 'sa_lesson_proof', 'sa_lesson_log', 'sa_lesson_places'):
        assert 'Asha' not in json.dumps([list(r) for r in q(srv, 'SELECT * FROM ' + t)])
    q(srv, 'DELETE FROM candidates WHERE owner_id=?', CO)
    assert ok(cl(srv).get(L))['lessons'][0]['proof'][0]['gone'] is True


def test_connector_tools(monkeypatch):
    import mcp_server as m
    sent = []
    monkeypatch.setattr(m.ats, 'post', lambda p, b: sent.append((p, b)) or {'ok': True})
    monkeypatch.setattr(m.ats, 'get', lambda p, params=None: sent.append((p, params)) or {'ok': True})
    m.tool_sa_suggest_lesson(5, 'client', 'company', 'seen', 'do', [1, 2, 3], 'bad', ['X'])
    m.tool_sa_read_lessons(5, reader='RA')
    m.tool_sa_missing_reasons()
    assert sent[0][0] == '/api/sa/lessons' and sent[0][1]['via'] == 'claude' and sent[1][1] == {'mandate_id': 5, 'for': 'RA', 'brief': 1}
    assert not [t['name'] for t in m.TOOLS if 'lesson' in t['name'] and 'approve' in t['name']]
