"""
Screening Agent, Wave 3B (modules/sa_report.py). Made-up people only.
Run:   pytest test_sa_report.py -q
"""
import pytest

import test_sa_lessons as X
from test_ra_search import ADMIN, CO, J1, J2, OADMIN, RIYA, card, cl, ok, ready, srv  # noqa: F401 (srv is a fixture)
from test_sa_check import add, link, names, q, screen
from test_sa_lessons import L, approved, no, three

CARD = '/api/sa/mandate/%d/report-card' % J1
OLD, APPROVED, NEW = '2026-11-10', '2026-11-20T00:00:00', '2026-12-01'


@pytest.fixture(autouse=True)
def fresh(srv):
    (X.fresh.__wrapped__ if hasattr(X.fresh, '__wrapped__') else X.fresh.__pytest_wrapped__.obj)(srv)


def string(srv, text, people, opened, day, mid=J1):
    s = ready(srv, text, mid)
    gid = screen(srv, [(card(n, 'Any Co'), 'open' if i < opened else 'skip', 75 if i < opened else 20) for i, n in enumerate(people)], sid=s['id'], mid=mid, day=day)
    q(srv, "UPDATE ra_strings SET created_at=? WHERE id=?", day + 'T09:00:00', s['id'])
    return s, gid


def lesson(srv, **kw):
    i = approved(srv, three(srv), **kw)
    q(srv, 'UPDATE sa_lessons SET approved_at=? WHERE id=?', APPROVED, i)
    return i


def eff(srv, i):
    return ok(cl(srv).get('%s/%d/effect' % (L, i)))


def advise(srv, i, status='Working', **kw):
    return cl(srv).post('%s/%d/advice' % (L, i), json=dict({'status': status, 'reason': 'Open went up after it', 'via': 'claude'}, **kw))


def test_before_and_after_two_new_strings(srv):
    n = names(80)
    i = lesson(srv)
    string(srv, 'one', n[:30], 6, OLD)
    string(srv, 'two', n[30:45], 9, NEW)
    e = eff(srv, i)
    assert not e['enough'] and e['verdict'] == 'not enough data' and '1 of 2 new strings' in e['missing'][0] and e['after']['open_percent'] == 'not enough data'
    no(advise(srv, i), 'Not enough data yet')
    string(srv, 'three', n[45:60], 3, NEW)
    string(srv, 'other client', n[60:80], 20, NEW, mid=J2)                            # does not count
    e = eff(srv, i)
    assert e['enough'] and (e['before']['people'], e['before']['open_percent'], e['after']['people'], e['after']['open_percent']) == (30, 20.0, 30, 40.0)
    assert e['after']['strings_count'] == 2


def test_a_string_written_before_the_approval_is_no_effect_of_an_ra_lesson(srv):
    n = names(30)
    a, b = lesson(srv), lesson(srv, about='cards', verdict='', names=[], suggestion='Skip people with panel assembly only')
    s, _g = string(srv, 'one', n, 5, NEW)
    q(srv, "UPDATE ra_strings SET created_at='2026-11-10T09:00:00' WHERE id=?", s['id'])
    assert (eff(srv, a)['after']['people'], eff(srv, b)['after']['people']) == (0, 30)          # the screening did use its rule


def test_sa_suggests_and_the_admin_decides(srv):
    n = names(80)
    i = lesson(srv)
    for t, p, d in (('one', n[:30], OLD), ('two', n[30:45], NEW), ('three', n[45:60], NEW)):
        string(srv, t, p, 5, d)
    ok(advise(srv, i))
    desk = lambda: ok(cl(srv).get('/api/sa/desk'))
    d = desk()
    assert d['advice'][0]['status'] == 'Approved' and d['advice'][0]['suggested_status'] == 'Working' and d['changes'] == []
    no(cl(srv).post('%s/%d/keep' % (L, i), json={'via': 'claude'}), 'on the ATS screen', 403)
    ok(cl(srv).post('%s/%d/keep' % (L, i), json={}))
    assert desk()['advice'] == [] and [x['id'] for x in desk()['changes']] == [i]
    ok(advise(srv, i)); ok(cl(srv).post('%s/%d/working' % (L, i), json={}))
    no(advise(srv, i), 'already Working')
    ok(advise(srv, i, 'Removed')); ok(cl(srv).post('%s/%d/remove' % (L, i), json={'reason': 'It did not help'}))
    no(advise(srv, i), 'is Removed'); assert advise(srv, i, 'Approved').status_code == 400
    assert ok(cl(srv).get(CARD))['lessons'] == {'working': 0, 'approved': 0, 'removed': 1}


def test_report_card(srv):
    n = names(24)
    e = ok(cl(srv).get(CARD))
    assert e['checks']['wrong_skips_per_100_checked'] == e['cvs']['good_choice_percent'] == 'not enough data' and e['cvs']['suggested'] == 0
    _s, gid = string(srv, 'one', n, 4, OLD)
    pid = {r['name']: r for r in q(srv, 'SELECT p.id, p.name, s.run_id, s.card_no FROM ra_people p JOIN ra_sightings s ON s.person_id=p.id WHERE s.group_id=?', gid)}
    for k, name in enumerate(n):
        p = pid[name]
        q(srv, 'INSERT INTO sa_checks (company_id, group_id, mandate_id, person_id, run_id, card_no, opinion, decision, created_at) VALUES (?,?,?,?,?,?,?,?,?)', CO, gid, J1, p['id'], p['run_id'], p['card_no'],
          'wrong_skip' if 4 <= k < 8 else 'agree', {4: 'yes', 5: 'yes', 7: 'no'}.get(k, ''), OLD + 'T11:00:00')
        if k < 4:
            for no_ in (1, 2):                                                             # two versions of the list: each person counts once
                q(srv, 'INSERT INTO sa_cv_list (company_id, group_id, mandate_id, list_no, position, person_id) VALUES (?,?,?,?,?,?)', CO, gid, J1, no_, k, p['id'])
    ids = [add(srv, x, 'Any Co', stage=st) for x, st in zip(n[:3] + [n[10]], ('Shared with Client', 'Screening', 'Screening', 'Shared with Client'))]
    for c, r in zip(ids, ('good', 'wrong', '', 'good')):
        assert link(srv, c)['status'] == 'linked'
        q(srv, 'UPDATE sa_links SET cv_result=? WHERE candidate_id=?', r, c)
    d = ok(cl(srv).get(CARD))
    assert d['checks'] == {'checked': 24, 'wrong_skips': 3, 'confirmed_by_admin': 2, 'waiting_for_admin': 1, 'refused_by_admin': 1, 'wrong_skips_per_100_checked': 12.5}
    assert d['cvs'] == {'suggested': 4, 'added_to_ats': 3, 'good_choice': 1, 'wrong_choice': 1, 'not_compared': 1, 'good_choice_percent': 'not enough data', 'shortlisted': 1}


def test_who_may_read(srv):
    i = lesson(srv)
    for u in (CARD, '%s/%d/effect' % (L, i)):
        assert cl(srv, RIYA).get(u).status_code == 403 and cl(srv, OADMIN).get(u).status_code == 404
    assert cl(srv, OADMIN).post('%s/%d/advice' % (L, i), json={'status': 'Working', 'reason': 'Any reason'}).status_code == 404


def test_tools(monkeypatch):
    import mcp_server as m
    sent = []
    monkeypatch.setattr(m.ats, 'post', lambda p, b: sent.append((p, b)) or {'ok': True})
    m.tool_sa_suggest_lesson_status(4, 'Working', 'Open went up')
    assert sent == [('/api/sa/lessons/4/advice', {'status': 'Working', 'reason': 'Open went up', 'via': 'claude'})]
