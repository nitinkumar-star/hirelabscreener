"""
Research Agent, Wave 3A: research notes, coverage sheet, RA tab and RA Desk
(modules/ra_notes.py, ra_coverage.py, ra_desk.py). Made-up data only.
Run:   pytest test_ra_desk.py -q
"""
import json
import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

CO, OTHER = 9571, 9572
ADMIN, RIYA, OADMIN, FREE = 95701, 95702, 95703, 95704
J1, J2, JO = 957101, 957102, 957103
NOTE = {'understanding': 'Sells LV switchgear to panel builders.', 'answers': [{'question': 'Relocation?', 'answer': 'No'}],
        'companies': {'target': [{'name': 'Demo Switchgear', 'proof': 'Makes MCCB, own website'}, {'name': 'Sample Electric India', 'proof': 'Makes ACB'}],
                      'acceptable': [{'name': 'Panel Works', 'proof': 'Panel builder'}], 'avoid': [{'name': 'Cable Mart'}], 'doubtful': []},
        'titles': ['Area Sales Manager'], 'keywords': ['MCCB', 'ACB']}


@pytest.fixture(scope='module')
def srv():
    os.environ.setdefault('DATA_DIR', tempfile.mkdtemp(prefix='rd_'))
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        import server
    server.app.config['TESTING'] = True
    c = server.get_db(); now = server.ts()

    def ins(t, **kw):
        c.execute(f"INSERT OR REPLACE INTO {t} ({','.join(kw)}) VALUES ({','.join('?' * len(kw))})", list(kw.values()))
    ins('companies', id=CO, name='Desk Co', status='active', created_at=now)
    ins('companies', id=OTHER, name='Desk Other', status='active', created_at=now)
    for uid, un, co, adm, role in ((ADMIN, 'rd_admin', CO, 1, 'user'), (RIYA, 'rd_riya', CO, 0, 'user'), (OADMIN, 'rd_other', OTHER, 1, 'user'),
                                   (FREE, 'rd_free', CO, 0, 'freelancer_sourcer')):
        ins('users', id=uid, username=un, password_hash='x', display_name=un, role=role, status='approved', company_id=co, is_company_admin=adm, created_at=now)
    for mid, co, who, role in ((J1, CO, RIYA, 'LV Sales Manager'), (J2, CO, ADMIN, 'LV Area Sales'), (JO, OTHER, OADMIN, 'X')):
        ins('mandates', id=mid, role=role, client='Demo Client', status='active', owner_id=co, assigned_user_id=who, created_at=now)
    c.execute("INSERT OR IGNORE INTO mandate_assignees (company_id, mandate_id, user_id, is_primary, added_by, added_at, is_active) VALUES (?,?,?,1,?,?,1)",
              (CO, J1, RIYA, RIYA, now))
    c.commit(); c.close()
    yield server


@pytest.fixture(autouse=True)
def fresh(srv):
    from modules import ra_notes, ra_search
    c = srv.get_db()
    for t in ('ra_notes_keep', 'ra_strings_keep'):
        c.execute('DROP TRIGGER ' + t)
    for t in ('ra_notes', 'ra_next_actions', 'ra_breakdown_changes', 'ra_coverage', 'ra_coverage_links', 'ra_strings', 'ra_families', 'ra_job_family',
              'ra_rules', 'memory_notes', 'mandate_job_profile'):
        c.execute('DELETE FROM ' + t)
    c.commit(); ra_notes.migrate(c); ra_search.migrate(c); c.close()


def cl(srv, uid=ADMIN):
    c = srv.app.test_client()
    with c.session_transaction() as s:
        s['user_id'] = uid
    return c


def ok(r):
    j = r.get_json()
    assert r.status_code == 200 and j['ok'], j
    return j


def no(r, code, word=''):
    assert r.status_code == code and word in r.get_json()['error'], r.get_json()


def save(srv, note=NOTE, mid=J1, **kw):
    return ok(cl(srv).post('/api/ra/mandate/%d/note' % mid, json=dict(note=note, **kw)))['draft']


def approved(srv, note=NOTE):
    d = save(srv, note)
    ok(cl(srv).post('/api/ra/notes/%d/approve' % d['id'], json={}))
    return d['id']


def string(srv, text, run=True, filters='', family='LV Sales'):
    a = cl(srv)
    s = ok(a.post('/api/ra/strings', json={'mandate_id': J1, 'family': family, 'text': text, 'filters': filters}))['string']
    if run:
        ok(a.post('/api/ra/strings/%d/approve' % s['id'], json={'confirmed': True, 'text': s['text']}))
        ok(a.post('/api/ra/strings/%d/searched' % s['id'], json={}))
    return s


def cover(srv, **q):
    return ok(cl(srv).get('/api/ra/coverage', query_string=dict({'family': 'LV Sales'}, **q)))


# ── who may see it ────────────────────────────────────────────────────────
def test_only_the_admin_of_the_same_company(srv):
    nid = approved(srv)
    ok(cl(srv).post('/api/ra/coverage', json={'family': 'LV Sales', 'items': [{'kind': 'city', 'name': 'Pune'}]}))
    cid, fid = cover(srv)['items'][0]['id'], cover(srv)['family_id']
    gets = ['/api/ra/desk', '/api/ra/coverage?family=LV+Sales', '/api/ra/memory-notes', '/api/ra/mandate/%d/note' % J1, '/api/ra/mandate/%d/overview' % J1,
            '/api/ra/notes/%d' % nid, '/api/ra/notes/%d/breakdown' % nid, '/api/ra/families/%d/rules' % fid]
    posts = ['/api/ra/mandate/%d/note' % J1, '/api/ra/mandate/%d/next' % J1, '/api/ra/notes/%d/approve' % nid, '/api/ra/notes/%d/breakdown' % nid,
             '/api/ra/coverage', '/api/ra/memory-notes/copy']
    for uid in (RIYA, FREE):
        assert all(cl(srv, uid).get(u).status_code == 403 for u in gets)
        assert all(cl(srv, uid).post(u, json={}).status_code == 403 for u in posts)
        assert cl(srv, uid).put('/api/ra/coverage/%d' % cid, json={'hidden': True}).status_code == 403
    o = cl(srv, OADMIN)
    assert all(o.get(u).status_code in (403, 404) for u in gets[3:] + ['/api/ra/coverage?family=LV+Sales'])
    assert o.put('/api/ra/coverage/%d' % cid, json={'hidden': True}).status_code in (403, 404)
    d = ok(o.get('/api/ra/desk'))
    assert [j['id'] for j in d['jobs']] == [JO] and not d['waiting'] and not d['families']


# ── research note ─────────────────────────────────────────────────────────
def test_versions_stay_and_only_the_screen_approves(srv):
    a = cl(srv)
    d = save(srv, via='claude')
    assert d['status'] == 'draft' and d['via'] == 'claude' and d['note']['companies']['ok'][0]['name'] == 'Panel Works'
    no(a.post('/api/ra/notes/%d/approve' % d['id'], json={'via': 'claude'}), 403)
    ok(a.post('/api/ra/notes/%d/approve' % d['id'], json={}))
    d2 = ok(a.post('/api/ra/mandate/%d/note' % J1, json={'note': {'worked': 'Brand names'}, 'based_on': 1}))
    assert 'companies' in d2['kept_from_before'] and d2['draft']['note']['titles'] == ['Area Sales Manager']
    r = ok(a.get('/api/ra/mandate/%d/note' % J1))
    assert r['approved']['version'] == 1 and r['draft']['version'] == 2          # the approved one stays in use
    no(a.post('/api/ra/mandate/%d/note' % J1, json={'note': {'worked': 'x'}, 'based_on': 1}), 409, 'newer')
    ok(a.post('/api/ra/notes/%d/approve' % r['draft']['id'], json={}))
    r = ok(a.get('/api/ra/mandate/%d/note' % J1))
    assert r['draft'] is None and [(v['version'], v['status']) for v in r['versions']] == [(2, 'approved'), (1, 'replaced')]
    assert ok(a.get('/api/ra/notes/%d' % d['id']))['note']['worked'] == ''
    c = srv.get_db()
    for q in ("UPDATE ra_notes SET body='{}'", 'DELETE FROM ra_notes'):
        with pytest.raises(Exception, match='cannot be changed|never deleted'):
            c.execute(q)
    c.close()


def test_nothing_is_cut_silently(srv):
    a, u = cl(srv), '/api/ra/mandate/%d/note' % J1
    no(a.post(u, json={'note': {}}), 400, 'empty')
    no(a.post(u, json={'note': {'understanding': 'x' * 4001}}), 400, '4000')
    no(a.post(u, json={'note': {'titles': ['t%d' % i for i in range(61)]}}), 400, '60')
    no(a.post(u, json={'note': {'companies': {'target': [{'name': 'Demo Switchgear'}], 'avoid': [{'name': 'Demo Switchgear Pvt Ltd'}]}}}), 400, 'two company lists')
    save(srv)
    no(a.post(u, json={'note': NOTE}), 400, 'Nothing changed')


def _profile(srv, status='edited'):
    c = srv.get_db()
    c.execute("INSERT INTO mandate_job_profile (company_id, mandate_id, profile, source_hash, status, edited_by, edited_at) VALUES (?,?,?,'h1',?,?,'2026-01-01')",
              (CO, J1, json.dumps({'summary': 'Mine', 'core': [{'skill': 'LV'}], 'companies': {'target': ['Demo Switchgear Ltd', 'Old Choice'], 'ok': ['Cable Mart'], 'avoid': []}}), status, ADMIN))
    c.commit(); c.close()


def _prof(srv):
    c = srv.get_db(); r = c.execute('SELECT * FROM mandate_job_profile WHERE mandate_id=?', (J1,)).fetchone(); c.close()
    return r, json.loads(r['profile'])


def test_breakdown_changes_only_what_is_ticked(srv):
    a, d = cl(srv), save(srv)
    no(a.get('/api/ra/notes/%d/breakdown' % d['id']), 409, 'Approve')
    ok(a.post('/api/ra/notes/%d/approve' % d['id'], json={}))
    u = '/api/ra/notes/%d/breakdown' % d['id']
    no(a.get(u), 409, 'no Job Breakdown')
    _profile(srv)
    r = ok(a.get(u))
    assert r['edited'] and r['same'] == 1
    assert {(c['name'], c['from'], c['to']) for c in r['changes']} == {
        ('Sample Electric India', '', 'target'), ('Panel Works', '', 'ok'), ('Cable Mart', 'ok', 'avoid'), ('Old Choice', 'target', '')}
    assert _prof(srv)[1]['companies']['ok'] == ['Cable Mart']                    # looking changes nothing
    pick = [{'name': 'Sample Electric India', 'to': 'target'}, {'name': 'Cable Mart', 'to': 'avoid'}]
    no(a.post(u, json={'changes': pick, 'base': 'old'}), 409, 'meanwhile')
    no(a.post(u, json={'changes': pick, 'base': r['base'], 'via': 'claude'}), 403)
    no(a.post(u, json={'changes': [], 'base': r['base']}), 400)
    no(a.post(u, json={'changes': [{'name': 'Not shown', 'to': 'target'}], 'base': r['base']}), 400)
    assert ok(a.post(u, json={'changes': pick, 'base': r['base']}))['changed'] == 2
    row, p = _prof(srv)
    assert p['companies'] == {'target': ['Demo Switchgear Ltd', 'Old Choice', 'Sample Electric India'], 'ok': [], 'avoid': ['Cable Mart']}
    assert p['summary'] == 'Mine' and row['source_hash'] == 'h1'
    c = srv.get_db(); b = c.execute('SELECT before FROM ra_breakdown_changes').fetchone(); c.close()
    assert json.loads(b['before'])['ok'] == ['Cable Mart']


def test_breakdown_limit_is_said(srv):
    nid = approved(srv, {'companies': {'target': [{'name': 'Maker%02d' % i} for i in range(31)]}})
    _profile(srv)
    a, u = cl(srv), '/api/ra/notes/%d/breakdown' % nid
    r = ok(a.get(u))
    no(a.post(u, json={'base': r['base'], 'changes': [c for c in r['changes'] if c['kind'] == 'add']}), 409, '30 names')


# ── coverage ──────────────────────────────────────────────────────────────
def test_terms_leave_out_what_is_excluded():
    from modules.ra_coverage import _places, terms
    assert terms('("LV sales" OR MCCB) AND (Demo Switchgear, ABB) NOT (cables OR ("wire sales" OR x)) AND "panel"') == ['LV sales', 'MCCB', 'Demo Switchgear', 'ABB', 'panel']
    assert terms('sales NOT "Cable Mart" OR ABB -solar') == ['sales', 'ABB']
    assert terms('sales NOT (never closed') == ['sales'] and terms('') == [] and terms(')) ((') == []
    assert _places('5 to 10 years, up to 15 LPA\nLocation: Pune / Bengaluru\nExclude Mumbai') >= {'pune'}
    assert 'mumbai' not in _places('Exclude Mumbai')


def test_tried_needs_a_string_that_was_run(srv):
    a = cl(srv)
    items = [{'kind': 'company', 'name': 'Demo Switchgear Pvt Ltd'}, {'kind': 'company', 'name': 'Cable Mart'}, {'kind': 'company', 'name': 'Late Electric'},
             {'kind': 'title', 'name': 'Area Sales Manager'}, {'kind': 'city', 'name': 'Bangalore'}, {'kind': 'wide', 'name': 'No company names'}]
    r = ok(a.post('/api/ra/coverage', json={'family': 'LV Sales', 'items': items + [{'kind': 'product', 'name': 'MCCB', 'tried': True}, {'kind': 'x', 'name': 'yy'}]}))
    assert r['added'] == 6 and [x['name'] for x in r['refused']] == ['MCCB', 'yy']
    assert not any(i['tried'] for i in cover(srv)['items'])
    s = string(srv, '("Demo Switchgear" OR ACB) AND "sales manager" NOT "Cable Mart"', filters='Pune, Bengaluru')
    late = string(srv, '"Late Electric"', run=False)
    t = {i['name']: i for i in cover(srv)['items']}
    assert {n for n, i in t.items() if i['tried']} == {'Demo Switchgear Pvt Ltd', 'Area Sales Manager', 'Bangalore'}
    assert t['Demo Switchgear Pvt Ltd']['strings'][0]['number'] == s['number']
    assert t['Late Electric']['strings'][0]['run'] is False                      # named in a draft, so not tried
    link = lambda n: ok(a.post('/api/ra/coverage', json={'family': 'LVS', 'items': [{'kind': 'wide', 'name': 'No company names', 'string': n}]}))
    assert 'not run' in link(late['number'])['refused'][0]['why'] and 'not found' in link('ZZ-1')['refused'][0]['why']
    assert link(s['number'])['linked'] == 1
    r = cover(srv, kind='wide')
    assert r['items'][0]['tried'] and r['summary']['wide'] == {'label': 'Wide searches', 'listed': 1, 'tried': 1}
    ok(a.put('/api/ra/coverage/%d' % r['items'][0]['id'], json={'unlink': s['id']}))
    assert not cover(srv, kind='wide')['items'][0]['tried']
    assert {i['name'] for i in cover(srv, open=1)['items']} == {'Cable Mart', 'Late Electric', 'No company names'}
    assert len(cover(srv, limit=2)['items']) == 2 and cover(srv, limit=2)['next_offset'] == 2
    assert 'finished' not in json.dumps(cover(srv)).lower()


def test_removed_item_comes_back_only_by_hand(srv):
    a = cl(srv)
    ok(a.post('/api/ra/mandate/%d/family' % J1, json={'family': 'LV Sales'}))
    r = ok(a.post('/api/ra/notes/%d/approve' % save(srv)['id'], json={}))
    assert r['added_to_coverage'] == 4                                          # target + acceptable companies, titles; not "avoid"
    i = [x for x in cover(srv)['items'] if x['name'] == 'Panel Works'][0]
    ok(a.put('/api/ra/coverage/%d' % i['id'], json={'hidden': True}))
    ok(a.post('/api/ra/notes/%d/approve' % save(srv, {'worked': 'y'})['id'], json={}))
    assert 'Panel Works' not in [x['name'] for x in cover(srv)['items']]
    assert ok(a.post('/api/ra/coverage', json={'mandate_id': J1, 'items': [{'kind': 'company', 'name': 'Panel Works'}]}))['added'] == 1
    assert 'Panel Works' in [x['name'] for x in cover(srv, mandate_id=J1, family='')['items']]


# ── next action, old Memory notes, desk ───────────────────────────────────
def test_old_memory_notes_are_copied_once_and_stay(srv):
    c = srv.get_db()
    for tags, ent, text in (('["ra"]', J1, 'LVS draft waits'), ('["ra"]', None, 'No job'), ('["extra"]', J1, 'Not RA'), ('["ra"]', JO, 'Foreign job')):
        c.execute("INSERT INTO memory_notes (company_id, scope, entity_id, title, content, tags, status, created_at, updated_at, created_by) VALUES (?,?,?,?,?,?,'active','2026-01-01','2026-01-02',?)",
                  (CO, 'mandate' if ent else 'general', ent, 'RA Status', text, tags, ADMIN))
    c.commit(); c.close()
    a = cl(srv)
    ok(a.post('/api/ra/mandate/%d/next' % J1, json={'text': 'Newer action'}))
    n = ok(a.get('/api/ra/memory-notes'))['notes']
    assert [(x['text'], x['can_copy']) for x in n] == [('LVS draft waits', True), ('No job', False), ('Foreign job', False)]
    ids = {'ids': [x['id'] for x in n]}
    no(a.post('/api/ra/memory-notes/copy', json=dict(ids, via='claude')), 403)
    assert ok(a.post('/api/ra/memory-notes/copy', json=ids))['copied'] == 1
    assert ok(a.post('/api/ra/memory-notes/copy', json=ids))['copied'] == 0
    o = ok(a.get('/api/ra/mandate/%d/overview' % J1))
    assert [x['text'] for x in o['next_actions']] == ['Newer action', 'LVS draft waits']
    c = srv.get_db(); assert c.execute("SELECT COUNT(*) FROM memory_notes WHERE status='active'").fetchone()[0] == 4; c.close()


def test_desk_shows_all_that_waits(srv):
    a = cl(srv)
    save(srv); string(srv, 'MCCB AND sales', run=False)
    ok(a.post('/api/ra/mandate/%d/family' % J1, json={'family': 'LV Sales'}))
    ok(a.post('/api/ra/rules/suggest', json={'level': 'family', 'mandate_id': J1, 'text': 'Skip cable sales', 'reason': 'Rejected twice'}))
    d = ok(a.get('/api/ra/desk'))
    assert {w['kind'] for w in d['waiting']} == {'note', 'string', 'rule'} and all(w['job'] for w in d['waiting'])
    assert d['jobs'][0]['id'] == J1 and d['jobs'][0]['note'] == 'draft' and d['total'] == 2
    assert ok(a.get('/api/ra/desk?q=area'))['jobs'][0]['id'] == J2
    f = d['families'][0]
    assert (f['name'], f['jobs'], f['rules']) == ('LV Sales', 1, 0)
    assert ok(a.get('/api/ra/families/%d/rules' % f['id']))['jobs'][0]['id'] == J1


def test_rejected_string_stays_but_cannot_be_used(srv):
    a = cl(srv)
    s = string(srv, '"Late Electric"', run=False)
    u = '/api/ra/strings/%d' % s['id']
    no(a.post(u + '/reject', json={'via': 'claude'}), 403)
    assert ok(a.post(u + '/reject', json={}))['string']['status'] == 'Rejected'
    assert not ok(a.get('/api/ra/desk'))['waiting']
    no(a.post(u + '/approve', json={'confirmed': True, 'text': s['text']}), 409, 'rejected')
    no(a.post(u + '/searched', json={}), 409, 'not approved')
    no(a.put(u, json={'text': 'other text'}), 409, 'is rejected')
    r = ok(a.get('/api/ra/mandate/%d' % J1))
    assert r['strings'][0]['number'] == s['number'] and not r['choices'] and not r['active']
    assert ok(a.post('/api/ra/strings', json={'replaces': s['id'], 'text': 'MCCB AND sales'}))['string']['replaces'] == s['number']


def test_screens_and_connector_are_wired(srv):
    html = open(os.path.join(ROOT, 'index.html'), encoding='utf-8').read()
    for x in ('<script src="/ra-desk-ui.js"', 'id="ra-view"', 'id="sb-radesk"', "['ra-view','ra']", "S.activeTab==='RA'", "sub === 'ra'", "tabPart === 'ra'"):
        assert x in html, x
    assert 'RARules.mount' not in html and 'RASearch.mount' not in html          # they live in the RA tab now
    assert cl(srv).get('/ra-desk-ui.js').status_code == 200
    import mcp_server as m
    t = {x['name']: x for x in m.TOOLS}
    for n, w in (('ra_read_note', False), ('ra_save_note', True), ('ra_set_next_action', True), ('ra_read_coverage', False), ('ra_update_coverage', True)):
        assert bool(t[n].get('write')) is w
    assert not [n for n in t if 'approve' in n and n != 'ra_approve_string']      # notes and rules have no approve tool
