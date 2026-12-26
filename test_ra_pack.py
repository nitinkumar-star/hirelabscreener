"""
Research Agent, Wave 4A: Research Pack and report card (modules/ra_pack.py). Made-up data only.
Run:   pytest test_ra_pack.py -q
"""
import json

import pytest

import test_ra_report as P
import test_ra_search as R
from test_ra_report import GOOD, LOW, person, screen
from test_ra_search import ADMIN, CO, FREE, J1, J2, OADMIN, RIYA, card, cl, ok, ready, srv  # noqa: F401 (srv is a fixture)

U = '/api/ra/mandate/%d/' % J1
CORE = [{'skill': 'LV switchgear', 'equivalents': ['MCCB', 'ACB']}]


@pytest.fixture(autouse=True)
def fresh(srv):
    P.fresh.__wrapped__(srv) if hasattr(P.fresh, '__wrapped__') else P.fresh.__pytest_wrapped__.obj(srv)
    c = srv.get_db()
    for trg in ('ra_notes_keep',):
        c.execute('DROP TRIGGER IF EXISTS ' + trg)
    for t in ('ra_job_family', 'ra_coverage', 'ra_coverage_links', 'ra_notes', 'ra_breakdown_changes', 'ra_rules', 'screen_feedback'):
        c.execute('DELETE FROM ' + t)
    from modules import ra_notes
    ra_notes.migrate(c)
    c.close()
    breakdown(srv, target=['Demo Switchgear India'], avoid=['Never Works'])


def breakdown(srv, core=CORE, **companies):
    c = srv.get_db()
    c.execute('DELETE FROM mandate_job_profile WHERE company_id=?', (CO,))
    c.execute("INSERT INTO mandate_job_profile (company_id, mandate_id, profile, status) VALUES (?,?,?,'edited')", (CO, J1, json.dumps(
        {'core': core, 'companies': dict({'target': [], 'ok': [], 'avoid': []}, **companies)})))
    c.commit(); c.close()


def ats(srv, name, company, title='Sales Manager', skills='MCCB, ACB', stage='Screening', mid=J2, **kw):
    c = srv.get_db()
    d = dict(name=name, company=company, designation=title, key_skills=skills, stage=stage, mandate_id=mid, owner_id=CO, created_at='2026-11-01', **kw)
    cid = c.execute('INSERT INTO candidates (%s) VALUES (%s)' % (','.join(d), ','.join('?' * len(d))), list(d.values())).lastrowid
    c.commit(); c.close()
    return cid


def family(srv, *mids):
    c = srv.get_db()
    fid = c.execute("SELECT id FROM ra_families WHERE company_id=? AND name='LV Sales'", (CO,)).fetchone()
    fid = fid[0] if fid else c.execute("INSERT INTO ra_families (company_id, code, name, name_key) VALUES (?,'LVS','LV Sales','lv sales')", (CO,)).lastrowid
    for m in mids:
        c.execute('INSERT OR REPLACE INTO ra_job_family (mandate_id, company_id, family_id) VALUES (?,?,?)', (m, CO, fid))
    c.commit(); c.close()
    return fid


def pack(srv):
    return ok(cl(srv).get(U + 'pack'))


def as_sent(d):
    return json.dumps(d, ensure_ascii=False, indent=2)          # what the connector sends


def test_only_this_function_and_product_counts_and_spellings_are_joined(srv):
    a = ats(srv, 'Asha Verma', 'Demo Switchgear Pvt Ltd')
    ats(srv, 'Asha Verma', 'Demo Switchgear Pvt Ltd', copied_from=a)                        # the same person on another job
    ats(srv, 'Vikram Rao', 'DEMO SWITCHGEAR LIMITED')
    ats(srv, 'Meena Pillai', 'Northern Electric')
    ats(srv, 'Suresh Nair', 'Northern')
    ats(srv, 'Kiran Shah', 'Panel Works', title='Production Manager')
    ats(srv, 'Tara Joshi', 'Cable House', skills='Wires')
    ats(srv, 'Omkar Das', 'Omkar Das')                                                       # the name stands in the company field
    d = pack(srv)
    assert d['companies'] == ['Demo Switchgear Pvt Ltd: 2 in ATS, 0 seen on Naukri, on the target list', 'Northern Electric: 2 in ATS, 0 seen on Naukri'] or \
        d['companies'] == ['DEMO SWITCHGEAR LIMITED: 2 in ATS, 0 seen on Naukri, on the target list', 'Northern Electric: 2 in ATS, 0 seen on Naukri']
    assert d['people']['in_ats'] == 5 and d['titles'] == ['Sales Manager: 5 in ATS, 0 seen on Naukri']
    assert d['job']['kind_of_work'] == 'Sales' and 'LV switchgear' in d['job']['products']
    m = ' '.join(d['missing'])
    assert 'No family is set' in m and 'No recorded search' in m


def test_screened_people_and_companies_that_are_not_on_the_list(srv):
    screen(srv, [(card('Asha Verma', 'Demo Switchgear'), 'open', '', GOOD), (card('Vikram Rao', 'New Maker'), 'open', '', GOOD), (card('Meena Pillai', 'Other Maker'), 'maybe', '', GOOD),
                 (card('Suresh Nair', 'Never Works'), 'skip', '', LOW), (card('Kiran Shah', 'Steel Plant', title='Quality Engineer'), 'skip', '', LOW)])
    d = pack(srv)
    assert d['not_on_list'] == ['New Maker: 1 seen, 1 Open, 0 Maybe', 'Other Maker: 1 seen, 0 Open, 1 Maybe']
    assert 'Never Works: 0 in ATS, 1 seen on Naukri, on the avoid list' in d['companies'] and 'Steel Plant' not in as_sent(d)
    assert '1 screenings have no recorded string' in ' '.join(d['missing'])


def test_outcomes_of_the_whole_family(srv):
    family(srv, J1, J2)
    person(srv, 'A', 'Not Interested', [('Shared with Client', '', '2026-11-03')])
    person(srv, 'B', 'Joined', mid=J2)
    person(srv, 'C', 'Client Rejected on Paper')
    c = srv.get_db(); c.execute("UPDATE candidates SET company='Demo Switchgear' WHERE name IN ('A','B') AND owner_id=?", (CO,))
    c.execute("UPDATE candidates SET company='Panel Works' WHERE name='C' AND owner_id=?", (CO,)); c.commit(); c.close()
    d = pack(srv)
    assert d['job']['jobs_counted'] == 2 and d['job']['family'] == 'LV Sales'
    assert d['outcomes'] == ['Demo Switchgear: 2 shortlisted, 1 selected, 0 rejected', 'Panel Works: 1 shortlisted, 0 selected, 1 rejected']


def test_best_and_weakest_strings_and_untried(srv):
    fid = family(srv, J1)
    names = ['%s %s' % (a, b) for a in 'Asha Vikram Meena Suresh Kiran'.split() for b in 'Verma Rao Pillai Nair Shah'.split()]
    good, weak, small = ready(srv, '"good words"'), ready(srv, '"weak words"'), ready(srv, '"small words"')
    screen(srv, [(card(n, 'Maker A'), 'open' if i < 20 else 'skip', '', GOOD) for i, n in enumerate(names)], sid=good['id'])
    screen(srv, [(card(n, 'Maker B', exp='15y 0m'), 'open' if i < 2 else 'skip', '', GOOD) for i, n in enumerate(names)], sid=weak['id'])
    screen(srv, [(card('Tara Joshi', 'Maker C'), 'open', '', GOOD)], sid=small['id'])
    ok(cl(srv).post('/api/ra/coverage', json={'family': 'LV Sales', 'items': [{'kind': 'company', 'name': 'Untried Co'}, {'kind': 'product', 'name': 'good words'}]}))
    d = pack(srv)
    assert len(d['best_strings']) == len(d['weakest_strings']) == 1
    assert d['best_strings'][0].startswith(good['number'] + ': 25 people, 20 Open (80%)') and d['weakest_strings'][0].startswith(weak['number'])
    assert d['untried'] == {'Companies': ['Untried Co']} and fid


def test_the_pack_stays_inside_the_limit_and_has_no_names_or_contacts(srv):
    fid = family(srv, J1)
    c = srv.get_db()
    c.executemany('INSERT INTO candidates (name, company, designation, key_skills, phone, email, stage, mandate_id, owner_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)',
                  [('Secretname%d Person' % i, 'Very Long Company Name Number %d Switchgear Division Mumbai' % (i % 400), 'Sales Manager for region %d, call 98%08d x%d@mail.test' % (i % 300, i, i),
                    'MCCB', '98%08d' % i, 'x%d@mail.test' % i, 'Interested', J1, CO, '2026-11-01') for i in range(3000)])
    c.executemany("INSERT INTO ra_coverage (company_id, family_id, kind, name, name_key) VALUES (?,?,?,?,?)",
                  [(CO, fid, k, 'Item with a rather long name %d' % i, 'i%d' % i) for i in range(200) for k in ('company', 'title', 'product', 'city', 'past_employer', 'wide')])
    c.commit(); c.close()
    s = ready(srv, ' OR '.join('"term %d"' % i for i in range(300)))
    screen(srv, [(card('Asha V%s' % chr(97 + i) * 3, 'Maker'), 'open', '', GOOD) for i in range(25)], sid=s['id'])
    d = pack(srv)
    text = as_sent(d)
    assert 5000 < len(text) <= 8000 and d['left_out']['companies'] > 300
    for x in ('secretname', '@', '980000', 'asha'):
        assert x not in text.lower(), x
    assert all(d[k] for k in ('companies', 'titles', 'outcomes', 'not_on_list', 'best_strings', 'untried'))


def test_report_card(srv):
    a = cl(srv)
    s = ready(srv, '"by ra"', via='claude')
    ok(a.post('/api/ra/strings/%d/reject' % R.draft(srv, '"no good"', via='claude')['id'], json={}))
    e = R.draft(srv, '"to edit"', via='claude')
    ok(a.put('/api/ra/strings/%d' % e['id'], json={'text': '"edited"'}))
    screen(srv, [(card('Asha Verma', 'Demo Switchgear'), 'open', '', GOOD), (card('Vikram Rao', 'New Maker'), 'skip', '', LOW)], sid=s['id'])
    person(srv, 'Asha Verma', 'Interested'); person(srv, 'Unknown Person', 'Placed')
    c = srv.get_db(); c.execute("UPDATE candidates SET company='Demo Switchgear Ltd' WHERE owner_id=?", (CO,)); c.commit(); c.close()
    n = ok(a.post(U + 'note', json={'via': 'claude', 'note': {'companies': {'target': [{'name': 'Demo Switchgear India'}, {'name': 'Found Works'}]}}}))
    nid = ok(a.get(U + 'note'))['draft']['id']
    ok(a.post('/api/ra/notes/%d/approve' % nid, json={}))
    b = ok(a.get('/api/ra/notes/%d/breakdown' % nid))
    ok(a.post('/api/ra/notes/%d/breakdown' % nid, json={'base': b['base'], 'changes': [{'name': 'Found Works', 'to': 'target'}]}))
    d = ok(a.get(U + 'report-card'))
    assert d['new_companies'] == ['Found Works'] and n
    assert (d['strings_run'], d['open_per_string'], d['new_per_string'], d['shortlisted'], d['selected'], d['linked_to_a_string']) == (1, 1.0, 2.0, 2, 1, 1)
    assert (d['strings'][0]['shortlisted'], d['strings'][0]['selected']) == (1, 0)
    fix = {x['what']: x['count'] for x in d['corrections']}
    assert fix['search strings rejected'] == 1 and fix['search strings changed before approval'] == 1 and fix['research notes rejected'] == 0


def test_empty_job_access_and_connector(srv):
    d = ok(cl(srv).get(U + 'report-card'))
    assert d['strings_run'] == 0 and d['open_per_string'] is None and d['new_companies'] == []
    breakdown(srv, core=[])
    assert 'No product is named' in ' '.join(pack(srv)['missing'])
    for u in ('pack', 'report-card'):
        assert cl(srv, RIYA).get(U + u).status_code == 403 and cl(srv, FREE).get(U + u).status_code == 403
        assert cl(srv, OADMIN).get(U + u).status_code in (403, 404) and srv.app.test_client().get(U + u).status_code in (302, 401)
    import mcp_server as m
    t = [x for x in m.TOOLS if x['name'] == 'ra_research_pack'][0]
    assert not t.get('write')
