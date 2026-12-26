"""
Screening Agent, Wave 1 (modules/sa_check.py, sa_links.py). Made-up people only; the AI is a fake.
Run:   pytest test_sa_check.py -q
"""
import json

import pytest

import test_ra_pack as K
from test_ra_pack import breakdown
from test_ra_report import GOOD
from test_ra_search import ADMIN, CO, FREE, J1, J2, JO, OADMIN, OTHER, RIYA, card, cl, ok, ready, srv  # noqa: F401 (srv is a fixture)

M = '/api/sa/mandate/%d' % J1


@pytest.fixture(autouse=True)
def fresh(srv):
    (K.fresh.__wrapped__ if hasattr(K.fresh, '__wrapped__') else K.fresh.__pytest_wrapped__.obj)(srv)
    q(srv, 'DELETE FROM sa_links'); q(srv, 'DELETE FROM sa_checks'); q(srv, 'DELETE FROM sa_cv_list'); q(srv, 'DELETE FROM sa_pages')
    q(srv, 'DELETE FROM candidate_reasons WHERE owner_id=?', CO)


def q(srv, sql, *a):
    c = srv.get_db()
    try:
        r = c.execute(sql, a).fetchall(); c.commit()
        return r
    finally:
        c.close()


def screen(srv, rows, sid=0, mid=J1, day='2026-11-10'):
    """rows: (card text, verdict, score). One or more batches of 10, as the real page sends them."""
    import test_ra_search as R
    runs = [R.paste(srv, [r[0] for r in rows[i:i + 10]], mid=mid, string_id=sid) for i in range(0, len(rows), 10)]
    for i, (gid, rid) in enumerate(runs):
        cards = json.loads(q(srv, 'SELECT cards FROM ext_screen_runs WHERE id=?', rid)[0][0])
        for n, (x, r) in enumerate(zip(cards, rows[i * 10:])):
            x.update(verdict=r[1], score=r[2], reason='AI reason', parts=GOOD)
            q(srv, 'UPDATE ra_sightings SET verdict=?, score=?, seen_at=? WHERE run_id=? AND card_no=?', r[1], r[2], day + 'T10:00:00', rid, n)
        q(srv, 'UPDATE ext_screen_runs SET cards=?, created_at=? WHERE id=?', json.dumps(cards), day + 'T10:00:00', rid)
    return gid


def names(n):
    a, b = ['Asha', 'Bharat', 'Chitra', 'Dev', 'Esha', 'Farid', 'Gita', 'Hari', 'Indu', 'Jatin'], ['Rao', 'Nair', 'Joshi', 'Pillai', 'Das', 'Shah', 'Verma', 'Iyer']
    return ['%s %s%s' % (a[i % 10], b[(i // 10) % 8], chr(97 + i // 80) * 3 if i >= 80 else '') for i in range(n)]


def url(gid, what):
    return '/api/sa/screening/%d/%s' % (gid, what)


def lst(srv, gid, offset=0):
    return ok(cl(srv).get(url(gid, 'list'), query_string={'offset': offset}))


def add(srv, name, company, mid=J1, channel='naukri', at=None, **kw):
    """A CV comes in the way every screen adds one: insert + the shared person check."""
    from modules import one_person
    c = srv.get_db()
    d = dict(dict(name=name, company=company, designation='Sales Manager', experience=6, location='Pune', stage='Screening', mandate_id=mid,
                  owner_id=CO, source_channel=channel, created_at='2026-11-12T09:00:00'), **kw)
    cid = c.execute('INSERT INTO candidates (%s) VALUES (%s)' % (','.join(d), ','.join('?' * len(d))), list(d.values())).lastrowid
    one_person.after_insert(c, cid)
    c.execute('UPDATE sa_links SET added_at=? WHERE candidate_id=?', (at or d['created_at'], cid))
    c.commit(); c.close()
    return cid


def link(srv, cid):
    ok(cl(srv).get(M))
    r = q(srv, 'SELECT * FROM sa_links WHERE candidate_id=?', cid)
    return dict(r[0]) if r else None


# ── check list ────────────────────────────────────────────────────────────
def test_the_picked_groups_and_their_order(srv):
    breakdown(srv, target=['Demo Switchgear India'], avoid=['Never Works'])
    rows = [(card('Asha Rao', 'Any Co'), 'skip', 20), (card('Bharat Nair', 'Any Co'), 'skip', 37), (card('Chitra Joshi', 'Any Co'), 'skip', 38),
            (card('Dev Pillai', 'Any Co'), 'maybe', 60), (card('Esha Das', 'Any Co'), 'maybe', 59), (card('Farid Shah', 'Any Co'), 'open', 80),
            (card('Gita Verma', 'Demo Switchgear Pvt Ltd'), 'skip', 10), (card('Hari Iyer', 'Demo Client Ltd'), 'maybe', 50), (card('Indu Rao', 'Any Co'), 'unknown', None),
            (card('Jatin Das', 'Never Works'), 'skip', 12)]
    d = lst(srv, screen(srv, rows))
    assert [(x['name'], x['why'][0][:12]) for x in d['cards'][:7]] == [
        ('Indu Rao', 'no verdict'), ('Hari Iyer', 'works at an '), ('Gita Verma', 'Skip, but wo'), ('Farid Shah', 'Open'), ('Dev Pillai', 'high Maybe'), ('Chitra Joshi', 'Skip, but ne'),
        ('Bharat Nair', 'random Skip')]
    c = d['counts']
    assert (c['cards'], c['people'], c['to_check'], c['open'], c['maybe'], c['skip'], c['unknown']) == (10, 10, 9, 1, 3, 5, 1)
    assert c['not_in_the_list'] == {'open': 0, 'maybe': 1, 'skip': 0, 'unknown': 0} and d['left'] == 0
    x = d['cards'][3]
    assert (x['title'], x['company'], x['experience'], x['city'], x['verdict'], x['score']) == ('Sales Manager', 'Any Co', 6.0, 'Pune', 'open', 80)


def test_480_cards_are_read_page_by_page_within_the_limit(srv):
    long = 'Key skills: ' + ', '.join('MCCB retail project %d' % i for i in range(60))
    rows = [(card(n, 'Any Co', extra=long), ('open', 'maybe', 'skip', 'skip')[i % 4], (75, 62, 41, 20)[i % 4]) for i, n in enumerate(names(480))]
    gid = screen(srv, rows)
    seen, off, pages = [], 0, 0
    while off is not None:
        d = lst(srv, gid, off)
        assert len(json.dumps({k: v for k, v in d.items() if k != 'ok'}, ensure_ascii=False, indent=2)) <= 40000 and 20 <= len(d['cards']) <= 45 or d['left'] == 0
        seen += [x['n'] for x in d['cards']]; off = d['next_offset']; pages += 1
        assert d['left'] == d['counts']['to_check'] - len(seen)
    c = d['counts']
    assert len(seen) == len(set(seen)) == c['to_check'] == 368 and pages > 5                    # 360 doubtful + 8 random Skips
    assert c['cards'] == 480 and c['to_check'] + sum(c['not_in_the_list'].values()) == c['people'] == 480
    again = lst(srv, gid, 360)
    assert [x['n'] for x in again['cards'] if 'random' in x['why'][0]] == seen[360:]            # the same ones each time


def test_two_cards_of_one_person_count_once_with_the_latest_card(srv):
    gid = screen(srv, [(card('Asha Rao'), 'skip', 40), (card('Asha Rao'), 'open', 70)])
    d = lst(srv, gid)
    assert (d['counts']['cards'], d['counts']['people'], d['counts']['same_person_again']) == (2, 1, 1)
    assert [(x['n'], x['verdict']) for x in d['cards']] == [(2, 'open')]


def test_people_already_in_the_ats_and_seen_before(srv):
    add(srv, 'Asha Rao', 'ABB India Ltd', mid=J2, stage='Not Interested')
    screen(srv, [(card('Bharat Nair'), 'open', 70)], day='2026-10-01', mid=J2)
    gid = screen(srv, [(card('Asha Rao'), 'open', 80), (card('Bharat Nair'), 'open', 70)])
    a, b = lst(srv, gid)['cards']
    assert a['in_ats']['stage'] == 'Not Interested' and a['in_ats']['sure'] and not a['in_ats']['this_job'] and a['seen_before'] == ''
    assert b['in_ats'] is None and b['seen_before'] != ''
    s = ok(cl(srv).get(M))['screening']
    assert s['in_ats_total'] == 1 and s['in_ats'][0]['name'] == 'Asha Rao'


def test_warning_when_cards_of_the_page_are_missing(srv):
    from modules import sa_check
    gid = screen(srv, [(card('Asha Rao'), 'open', 70)])
    assert 'not known' in lst(srv, gid)['missing_cards']
    c = srv.get_db(); rid = c.execute('SELECT id FROM ext_screen_runs WHERE group_id=?', (gid,)).fetchone()[0]
    sa_check.note_page(c, J1, [rid], 40, 37, 35); c.close()
    w = ok(cl(srv).get(M))['screening']['warning']
    assert 'About 3 cards' in w and '2 cards were screened but could not be saved' in w


REAL = 'Asha Rao\n%s\n4y 0m\n₹ 9 Lacs\nPune\n%s\nSales Manager at Demo Switchgear Pvt Ltd\nEducation\nB.Tech\nKey skills\nMCCB'


def test_a_page_label_is_not_a_city_and_an_earlier_job_is_not_the_current_one(srv):
    from modules import card_facts as cf, ra_people, screen_page
    breakdown(srv, target=['Demo Switchgear'])
    old = {'name': 'Asha Rao', 'card': REAL % ('ai_text\nHidden gem', 'Previous')}
    p = ra_people.person_of(old)
    assert (p['location'], p['company'], p['no_current_job']) == ('Pune', 'Demo Switchgear Pvt Ltd', True)      # still recognised by the last employer
    f = screen_page.card_fields(old['card'], 'Asha Rao')
    assert (f['current_company'], f['previous']) == ('', 'Sales Manager at Demo Switchgear Pvt Ltd')
    assert not cf.previous_only(REAL % ('', 'Current')) and not cf.previous_only('Asha Rao\nSales Manager at ABB\nPrevious: Engineer at Havells')
    assert cf.previous_only('Asha Rao\nPrevious: Engineer at Havells') and not cf.previous_only('Asha Rao\nSales Manager at ABB')
    gid = screen(srv, [(old['card'], 'skip', 20), (card('Dev Pillai', 'Demo Switchgear'), 'skip', 20)])
    x = {c['name']: c for c in lst(srv, gid)['cards']}
    assert x['Dev Pillai']['why'] == ['Skip, but works at a target company now'] and x['Asha Rao']['why'] == ['random Skip']
    a = x['Asha Rao']
    assert (a['city'], a['company'], a['title'], a['no_current_job']) == ('Pune', '', '', 'Last job: Sales Manager at Demo Switchgear Pvt Ltd')
    q(srv, "UPDATE ra_people SET location='ai_text' WHERE name='Asha Rao'")                       # saved by the earlier version
    c = srv.get_db(); ra_people.fix_cities(c); c.close()
    assert q(srv, "SELECT location FROM ra_people WHERE name='Asha Rao'")[0][0] == 'Pune'


def test_the_effect_of_an_earlier_job_on_the_score_is_only_counted(srv):
    breakdown(srv, target=['Demo Switchgear'], avoid=['Never Works'])
    from modules import card_facts as cf
    limits, ai = {}, {'role_fit': 3, 'domain_fit': 2, 'core_fit': 2}
    texts = {'Asha Rao': REAL % ('', 'Previous'), 'Dev Pillai': (REAL % ('', 'Previous')).replace('Asha Rao', 'Dev Pillai').replace('Demo Switchgear Pvt Ltd', 'Never Works'),
             'Gita Shah': (REAL % ('', 'Current')).replace('Asha Rao', 'Gita Shah')}
    lists = {'target': ['Demo Switchgear'], 'avoid': ['Never Works']}
    got = {k: cf.combine(ai, cf.card_facts(t, limits, lists), limits) for k, t in texts.items()}
    gid = screen(srv, [(t, got[k]['verdict'], got[k]['score']) for k, t in texts.items()])
    for rid, cards in q(srv, 'SELECT id, cards FROM ext_screen_runs WHERE group_id=?', gid):
        cards = json.loads(cards)
        for c, k in zip(cards, texts):
            c.update(parts=got[k]['parts'], reason=got[k]['reason'])
        q(srv, 'UPDATE ext_screen_runs SET cards=? WHERE id=?', json.dumps(cards), rid)
    before = q(srv, 'SELECT cards FROM ext_screen_runs WHERE group_id=?', gid)[0][0]
    d = ok(cl(srv).get('/api/sa/score-effect'))
    assert (d['cards'], d['no_current_job'], d['other_company_class'], d['score_changes']) == (3, 2, 2, 2)
    # the counter works out today's score exactly as the screening did
    assert got['Dev Pillai']['verdict'] == 'skip' and [(x['name'], x['was'], x['now']) for x in d['examples'] if x['name'] == 'Dev Pillai'] == [
        ('Dev Pillai', 'skip %d' % got['Dev Pillai']['score'], 'skip %d' % got['Dev Pillai']['score'])]
    assert d['verdicts']['skip to maybe'] == 1
    assert q(srv, 'SELECT cards FROM ext_screen_runs WHERE group_id=?', gid)[0][0] == before
    assert cl(srv, RIYA).get('/api/sa/score-effect').status_code == 403 and ok(cl(srv, OADMIN).get('/api/sa/score-effect'))['cards'] == 0


# ── checks and the admin's yes ────────────────────────────────────────────
def save(srv, gid, *items, **kw):
    return cl(srv).post(url(gid, 'checks'), json=dict({'items': [dict(zip(('n', 'opinion', 'reason'), i)) for i in items], 'via': 'claude'}, **kw))


def yes(srv, gid, *who, **kw):
    return cl(srv).post(url(gid, 'decide'), json=dict({'items': [{'n': n, 'name': x} for n, x in who], 'answer': 'yes', 'confirmed': True, 'user_words': 'haan, dono Open karo', 'via': 'claude'}, **kw))


def fb(srv):
    return [tuple(r) for r in q(srv, 'SELECT name, ai_verdict, my_verdict, reason FROM screen_feedback WHERE company_id=? ORDER BY name', CO)]


def test_opinion_changes_nothing_and_yes_teaches_the_screening_ai(srv):
    gid = screen(srv, [(card('Asha Rao'), 'skip', 40), (card('Bharat Nair', 'Siemens'), 'skip', 41), (card('Chitra Joshi', 'Legrand'), 'open', 70)])
    before = [r[0] for r in q(srv, 'SELECT cards FROM ext_screen_runs WHERE group_id=?', gid)]
    r = ok(save(srv, gid, (1, 'wrong_skip', 'Sells MCCB at a target maker'), (2, 'wrong_skip', 'Panel builder sales'), (3, 'agree', 'Right product and level')))
    assert r['waiting_for_the_admin'] == 2 and fb(srv) == []                                  # SA's opinion is not the admin's decision
    for bad in ({'confirmed': False}, {'user_words': ''}, {'answer': 'no'}, {'answer': 'undo'}):
        assert yes(srv, gid, (1, 'Asha Rao'), **bad).status_code in (400, 403), bad
    assert yes(srv, gid, (1, 'Asha Rao'), (2, 'Someone Else')).status_code == 409 and fb(srv) == []     # all or nothing
    assert yes(srv, gid, (3, 'Chitra Joshi')).status_code == 409
    ok(yes(srv, gid, (1, 'Asha Rao')))
    assert fb(srv) == [('Asha Rao', 'skip', 'open', 'Sells MCCB at a target maker')]
    assert yes(srv, gid, (1, 'Asha Rao')).status_code == 409
    ok(cl(srv).post(url(gid, 'decide'), json={'items': [{'n': 2, 'name': 'Bharat Nair'}], 'answer': 'no', 'confirmed': True}))
    w = {x['name']: x for x in ok(cl(srv).get(M))['screening']['wrong_skips']}
    assert (w['Asha Rao']['decision'], w['Asha Rao']['decided_via'], w['Asha Rao']['decided_words'], w['Bharat Nair']['decision']) == ('yes', 'claude', 'haan, dono Open karo', 'no')
    assert (w['Asha Rao']['verdict'], w['Asha Rao']['score']) == ('skip', 40)
    assert save(srv, gid, (1, 'agree', 'Changed my mind')).status_code == 409                  # the admin decided
    assert [r[0] for r in q(srv, 'SELECT cards FROM ext_screen_runs WHERE group_id=?', gid)] == before
    ok(cl(srv).post(url(gid, 'decide'), json={'items': [{'n': 1, 'name': 'Asha Rao'}], 'answer': 'undo', 'confirmed': True}))
    assert fb(srv)[0][2:] == ('', '')


def test_undo_gives_back_the_earlier_click(srv):
    gid = screen(srv, [(card('Asha Rao'), 'skip', 40)])
    c = json.loads(q(srv, 'SELECT cards FROM ext_screen_runs WHERE group_id=?', gid)[0][0])[0]
    ok(cl(srv).post('/api/extension/screen/feedback', json={'mandate_id': J1, 'items': [{'key': 'k', 'name': c['name'], 'text': c['card'], 'ai_verdict': 'skip', 'my_verdict': 'skip', 'reason': 'too far'}]}))
    ok(save(srv, gid, (1, 'wrong_skip', 'Sells MCCB')))
    ok(yes(srv, gid, (1, 'Asha Rao')))
    assert fb(srv) == [('Asha Rao', 'skip', 'open', 'Sells MCCB')]                            # one row, not two
    ok(cl(srv).post(url(gid, 'decide'), json={'items': [{'n': 1, 'name': 'Asha Rao'}], 'answer': 'undo', 'confirmed': True}))
    assert fb(srv)[0][2:] == ('skip', 'too far')


def test_checks_refuse_what_does_not_fit(srv):
    gid = screen(srv, [(card('Asha Rao'), 'skip', 40), (card('Bharat Nair', 'Siemens'), 'open', 70), (card('Chitra Joshi', 'Legrand'), 'unknown', None)])
    for bad in ((1, 'wrong_open', 'Reason here'), (2, 'wrong_skip', 'Reason here'), (3, 'agree', 'Reason here'), (9, 'agree', 'Reason here'), (1, 'perfect', 'Reason here'),
                (1, 'agree', ''), (1, 'agree', 'Call 98' + '76543210 now'), (1, 'agree', 'She is a woman, so fine'), (1, 'agree', 'x' * 241)):
        assert save(srv, gid, bad).status_code == 400, bad
    assert q(srv, 'SELECT COUNT(*) FROM sa_checks')[0][0] == 0


def test_cv_list_keeps_order_and_needs_the_yes_for_a_skip(srv):
    gid = screen(srv, [(card('Asha Rao'), 'skip', 40), (card('Bharat Nair', 'Siemens'), 'open', 70), (card('Chitra Joshi', 'Legrand'), 'maybe', 60)])
    post = lambda *n: cl(srv).post(url(gid, 'cvs'), json={'items': [{'n': i, 'reason': 'Good reason %d' % i} for i in n], 'via': 'claude'})
    assert post(1, 2).status_code == 409 and post(2, 2).status_code == 400
    assert ok(post(3, 2))['list_no'] == 1
    ok(cl(srv).post(url(gid, 'opened'), json={'n': 2, 'opened': True}))
    assert cl(srv).post(url(gid, 'opened'), json={'n': 3, 'opened': True, 'via': 'claude'}).status_code == 403
    ok(save(srv, gid, (1, 'wrong_skip', 'Sells MCCB'))); ok(yes(srv, gid, (1, 'Asha Rao')))
    add(srv, 'Chitra Joshi', 'Legrand')
    r = ok(post(1, 2, 3))
    assert r['list_no'] == 2 and [x['name'] for x in r['already_in_ats']] == ['Chitra Joshi']
    l = ok(cl(srv).get(M))['screening']['cv_list']
    assert [(x['position'], x['name'], x['opened']) for x in l] == [(1, 'Asha Rao', ''), (2, 'Bharat Nair', 'marked by you'), (3, 'Chitra Joshi', 'added to the ATS')]
    assert q(srv, 'SELECT COUNT(*) FROM sa_cv_list WHERE list_no=1')[0][0] == 2                  # the first list is kept


# ── where a CV came from ──────────────────────────────────────────────────
def test_a_cv_is_linked_only_when_it_is_certain(srv):
    s = ready(srv)
    screen(srv, [(card('Asha Rao', 'ABB India'), 'open', 70), (card('Bharat Nair', 'Siemens'), 'open', 70), (card('Dev Pillai', 'Legrand', exp='6y 0m'), 'open', 70),
                 (card('Hari Iyer', 'Demo Works'), 'open', 70), (card('Hari Iyer', 'Demo Works', exp='7y 0m', city='Nashik'), 'open', 70)], sid=s['id'])
    a = link(srv, add(srv, 'Asha Rao', 'ABB Ltd', experience=7))                                # company and experience differ a little
    assert a['status'] == 'linked'
    for name, company, kw in (('Bharat Nair', 'Another Firm', {}), ('Dev Pillai', 'Legrand', {'experience': 15})):
        x = link(srv, add(srv, name, company, **kw))
        assert (x['status'], x['how'], x['person_id']) == ('unsure', 'only the name agrees', 0), name
    assert link(srv, add(srv, 'Zoya Khan', 'ABB India'))['status'] == 'none'
    assert link(srv, add(srv, 'Asha Rao', 'ABB Ltd', mid=J2, channel='linkedin')) is None
    d = ok(cl(srv).get(M))
    assert {x['name'] for x in d['source_not_confirmed']} == {'Bharat Nair', 'Dev Pillai'}
    assert [(x['string'], x['cvs_added']) for x in d['by_string']] == [(s['number'], 1)]


def test_time_decides_too(srv):
    screen(srv, [(card('Asha Rao'), 'open', 70), (card('Bharat Nair', 'Siemens'), 'open', 70)])
    assert link(srv, add(srv, 'Asha Rao', 'ABB', created_at='2026-11-09T09:00:00'))['status'] == 'none'      # was in the ATS before the screening
    x = link(srv, add(srv, 'Bharat Nair', 'Siemens', created_at='2027-01-20T09:00:00'))
    assert x['status'] == 'unsure' and '60 days' in x['how']


def test_an_earlier_employer_in_the_cv_counts(srv):
    screen(srv, [(card('Asha Rao', 'ABB India'), 'open', 70)])
    cid = add(srv, 'Asha Rao', 'New Employer')
    q(srv, "INSERT INTO work_history (candidate_id, company, designation) VALUES (?, 'ABB India Limited', 'Sales Manager')", cid)
    assert link(srv, cid)['status'] == 'linked'


def test_the_admin_chooses_on_screen(srv):
    screen(srv, [(card('Asha Rao', 'ABB India'), 'open', 70)])
    cid = add(srv, 'Asha Rao', 'Another Firm'); l = link(srv, cid)
    u = ok(cl(srv).get(M))['source_not_confirmed'][0]
    pid = u['cards'][0]['person_id']
    go = lambda p, **kw: cl(srv).post('/api/sa/links/%d/choose' % l['id'], json=dict({'person_id': p}, **kw))
    assert go(pid, via='claude').status_code == 403 and go(pid + 99).status_code == 400
    assert cl(srv).post('/api/sa/cvs/%d/result' % l['id'], json={'result': 'good', 'reason': 'Fits well'}).status_code == 409
    ok(go(pid))
    assert link(srv, cid)['status'] == 'linked' and go(0).status_code == 409
    assert ok(cl(srv).get(M + '/cvs'))['cvs'][0]['linked_because'] == 'chosen by the admin'


def test_results_follow_the_person_and_the_string(srv):
    s = ready(srv); t = ready(srv, 'other AND string')
    g = screen(srv, [(card('Asha Rao'), 'open', 70), (card('Bharat Nair', 'Siemens'), 'open', 70), (card('Chitra Joshi', 'Legrand'), 'maybe', 50)], sid=s['id'])
    a = add(srv, 'Asha Rao', 'ABB', stage='Placed'); b = add(srv, 'Bharat Nair', 'Siemens', stage='Client Rejected on Paper'); c = add(srv, 'Chitra Joshi', 'Legrand')
    q(srv, "INSERT INTO candidate_reasons (owner_id, candidate_id, mandate_id, reason_code, detail) VALUES (?,?,?,'profile_mismatch','no LV panels')", CO, b, J1)
    q(srv, 'UPDATE candidates SET mandate_id=? WHERE id=?', J2, c)                               # moved to another job: the link stays
    copy = q(srv, "INSERT INTO candidates (name, company, mandate_id, owner_id, copied_from, stage) VALUES ('Asha Rao','ABB',?,?,?,'Screening') RETURNING id", J2, CO, a)[0][0]
    d = ok(cl(srv).get(M + '/cvs?string_id=%d' % s['id']))
    x = d['by_string'][0]
    assert (x['string'], x['cvs_added'], x['shared'], x['shortlisted'], x['selected'], x['rejected'], x['reasons'], x['not_on_this_job_now']) == (s['number'], 3, 2, 2, 1, 1, {'Profile mismatch': 1}, 1)
    by = {r['name']: r for r in d['cvs']}
    assert by['Asha Rao']['stage'] == 'Placed' and by['Bharat Nair']['rejected_because'] == 'Profile mismatch: no LV panels' and by['Chitra Joshi']['job_now']
    assert by['Asha Rao']['card']['verdict'] == 'open' and 'ABB India' in by['Asha Rao']['card']['text']
    r = ok(cl(srv).post('/api/sa/cvs/%d/result' % by['Asha Rao']['link_id'], json={'result': 'good', 'reason': 'Card and CV agree', 'via': 'claude'}))
    assert r['result'] == 'good' and ok(cl(srv).get(M))['by_string'][0]['good'] == 1
    ok(cl(srv).post('/api/ra/analyses/%d/link' % g, json={'string_id': t['id']}))                 # the screening's string is corrected
    assert ok(cl(srv).get(M))['by_string'][0]['string'] == t['number']
    assert cl(srv).delete('/api/candidates/%d' % a).status_code == 200                            # the original goes, the copy keeps the link
    assert q(srv, 'SELECT candidate_id FROM sa_links WHERE id=?', by['Asha Rao']['link_id'])[0][0] == copy


def test_the_extension_and_an_update_are_noted(srv):
    screen(srv, [(card('Asha Rao'), 'open', 70)], day='2026-12-01')
    body = {'mandate_id': J1, 'name': 'Asha Rao', 'company': 'ABB India', 'experience': 6, 'location': 'Pune', 'email': 'asha@example.com', 'designation': 'Sales Manager'}
    r = cl(srv).post('/api/extension/push', json=body).get_json()
    q(srv, "UPDATE sa_links SET added_at='2026-12-05T10:00:00'")
    assert link(srv, r['candidate_id'])['status'] == 'linked'
    r2 = cl(srv).post('/api/extension/push', json=dict(body, mandate_id=J2)).get_json()           # known person, second job
    assert r2['action'] == 'added' and len(q(srv, 'SELECT id FROM sa_links')) == 2


def test_old_candidates_show_the_count_first(srv):
    screen(srv, [(card('Asha Rao'), 'open', 70), (card('Bharat Nair', 'Siemens'), 'open', 70), (card('Dev Pillai', 'Legrand'), 'open', 70)])
    a = K.ats(srv, 'Asha Rao', 'ABB', mid=J1, experience=6, location='Pune'); K.ats(srv, 'Bharat Nair', 'Elsewhere', mid=J1); K.ats(srv, 'Dev Pillai', 'Legrand', mid=J1, experience=6)
    q(srv, "UPDATE candidates SET created_at='2026-11-12T09:00:00' WHERE owner_id=? AND name<>'Dev Pillai'", CO)   # Dev was there before the screening
    K.ats(srv, 'Asha Rao', 'ABB', mid=J2, copied_from=a, experience=6)
    q(srv, "UPDATE candidates SET created_at='2026-11-20T09:00:00' WHERE copied_from=?", a)
    u = '/api/sa/links/old'
    n = ok(cl(srv).get(u))
    assert (n['linked'], n['unsure']) == (1, 1) and q(srv, 'SELECT COUNT(*) FROM sa_links')[0][0] == 0
    assert cl(srv).post(u, json={}).status_code == 403 and cl(srv).post(u, json={'confirmed': True, 'via': 'claude'}).status_code == 403
    assert ok(cl(srv).post(u, json={'confirmed': True}))['linked'] == 1
    assert ok(cl(srv).get(u))['linked'] == 0 and link(srv, a)['status'] == 'linked'


# ── safety ────────────────────────────────────────────────────────────────
def test_who_can_use_it(srv):
    gid = screen(srv, [(card('Asha Rao'), 'open', 70)]); l = link(srv, add(srv, 'Asha Rao', 'ABB'))['id']
    gets = [M, M + '/cvs', url(gid, 'list'), '/api/sa/links/old']
    posts = [url(gid, x) for x in ('checks', 'decide', 'cvs', 'opened')] + ['/api/sa/links/%d/choose' % l, '/api/sa/cvs/%d/result' % l, '/api/sa/links/old']
    for uid in (RIYA, FREE):
        assert {cl(srv, uid).get(p).status_code for p in gets} == {403} and {cl(srv, uid).post(p, json={}).status_code for p in posts} == {403}
    o = cl(srv, OADMIN)
    assert {o.get(p).status_code for p in gets[:3]} <= {403, 404} and {o.post(p, json={'items': [{'n': 1}], 'result': 'good', 'reason': 'Reason', 'person_id': 0}).status_code for p in posts[:-1]} <= {400, 403, 404}
    assert ok(o.get('/api/sa/links/old')) == {'ok': True, 'linked': 0, 'unsure': 0}


def test_adding_a_cv_and_screening_work_when_this_fails(srv, monkeypatch):
    q(srv, 'ALTER TABLE sa_links RENAME TO sa_links_x')
    try:
        r = cl(srv).post('/api/extension/push', json={'mandate_id': J1, 'name': 'Asha Rao', 'company': 'ABB', 'email': 'asha@example.com'}).get_json()
        assert r['action'] == 'added'
        assert cl(srv).delete('/api/candidates/%d' % r['candidate_id']).status_code == 200
    finally:
        q(srv, 'ALTER TABLE sa_links_x RENAME TO sa_links')


def test_no_contact_details_are_kept(srv):
    gid = screen(srv, [(card('Asha Rao', extra='call 98' + '76543210 asha@example.com'), 'open', 70)])
    t = json.dumps(lst(srv, gid))
    assert '76543210' not in t and 'example.com' not in t


def test_connector_tools(monkeypatch):
    import mcp_server as m
    t = {x['name']: x for x in m.TOOLS if x['name'].startswith('sa_')}
    assert {k: bool(v['write']) for k, v in t.items()} == {'sa_check_list': False, 'sa_cv_results': False, 'sa_save_checks': True, 'sa_record_yes': True, 'sa_save_cv_list': True, 'sa_save_cv_check': True}
    sent = []
    monkeypatch.setattr(m.ats, 'post', lambda p, b: sent.append((p, b)) or {'ok': True})
    m.tool_sa_record_yes(7, [{'n': 1, 'name': 'A'}], 'haan')
    assert sent[0][1]['confirmed'] is False and sent[0][1]['via'] == 'claude' and sent[0][0] == '/api/sa/screening/7/decide'
