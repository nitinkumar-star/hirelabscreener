"""
Settings -> Features (modules/features.py): install / uninstall per user, on / off per
company, and the promise that goes with it: a feature never shows a recruiter somebody
else's data. (Every /api route is also probed for that in test_recruiter_access.py.)

Run:   pytest test_features.py -q
"""
import os
import re
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
CO, CO2, ADMIN, RIYA, RAJ, OTHER = 961, 962, 9611, 9612, 9613, 9614


@pytest.fixture(scope='module')
def srv():
    os.environ.setdefault('DATA_DIR', tempfile.mkdtemp(prefix='feat_'))
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        import server
    server.app.config['TESTING'] = True
    c = server.get_db(); now = server.ts()

    def ins(t, **kw):
        return c.execute(f"INSERT OR REPLACE INTO {t} ({','.join(kw)}) VALUES ({','.join('?' * len(kw))})", list(kw.values())).lastrowid
    for i in (CO, CO2):
        ins('companies', id=i, name='Feat %d' % i, status='active', created_at=now)
    for uid, un, co, adm in ((ADMIN, 'ft_admin', CO, 1), (RIYA, 'ft_riya', CO, 0), (RAJ, 'ft_raj', CO, 0), (OTHER, 'ft_other', CO2, 1)):
        ins('users', id=uid, username=un, password_hash='x', display_name=un, role='user', status='approved', company_id=co, is_company_admin=adm, created_at=now)
    ids = {}
    for who, uid in (('Riya', RIYA), ('Raj', RAJ)):
        m = ins('mandates', client=who + 'Client', role=who + 'Role', owner_id=CO, assigned_user_id=uid, status='active', created_at=now)
        cid = ins('candidates', mandate_id=m, name=who + 'Person', phone='98%08d' % uid, owner_id=CO, stage='Screening', company='Sharedco', created_at=now)
        ins('memory_notes', company_id=CO, scope='candidate', entity_id=cid, entity_name=who + 'Person', title=who + 'Note', content=who + 'Note secret', created_by=uid, created_at=now, updated_at=now)
        ids[who] = (m, cid)
    c.commit(); c.close()
    return server, ids


def cl(server, uid):
    c = server.app.test_client()
    with c.session_transaction() as s:
        s['user_id'] = uid
    return c


def feats(c):
    return {f['key']: f for f in c.get('/api/features').get_json()['features']}


def test_every_menu_item_is_a_feature_or_core(srv):
    """A new menu item must be added to FEATURES (or CORE), else nobody can uninstall it."""
    from modules import app_nav, features
    with open(os.path.join(ROOT, 'index.html'), encoding='utf-8') as f:
        menu = {i['id'] for i in app_nav.parse_sidebar(f.read())['items']}
    assert menu == features.CORE | {'sb-' + k for k in features.KEYS}


def test_uninstall_changes_only_my_own_menu(srv):
    server, _ = srv
    riya, raj = cl(server, RIYA), cl(server, RAJ)
    assert riya.get('/api/workspace').get_json()['hidden_features'] == []
    r = riya.post('/api/features/memory', json={'installed': False, 'user_id': RAJ})
    assert r.status_code == 200 and r.get_json()['hidden_features'] == ['sb-memory']
    assert riya.get('/api/workspace').get_json()['hidden_features'] == ['sb-memory']
    assert feats(riya)['memory']['installed'] is False
    for other in (raj, cl(server, ADMIN), cl(server, OTHER)):        # nobody else changed, nobody else is shown
        assert other.get('/api/workspace').get_json()['hidden_features'] == []
        assert feats(other)['memory']['installed'] is True
    assert riya.get('/api/memory').status_code == 200                 # data stays
    assert riya.post('/api/features/memory', json={'installed': True}).get_json()['hidden_features'] == []
    assert riya.post('/api/features/memory', json={'installed': 'no'}).status_code == 400


def test_admin_switch_is_for_the_whole_company_only(srv):
    server, _ = srv
    adm, riya = cl(server, ADMIN), cl(server, RIYA)
    assert riya.post('/api/features/calldesk/company', json={'on': False}).status_code == 403
    assert riya.get('/call-desk').status_code == 200
    assert adm.post('/api/features/calldesk/company', json={'on': False}).status_code == 200
    for c in (adm, riya):
        assert c.get('/api/workspace').get_json()['company_off_features'] == ['sb-calldesk']
        r = c.get('/call-desk')
        assert r.status_code == 403 and 'off for your company' in r.get_data(as_text=True)
    assert riya.post('/api/features/calldesk', json={'installed': True}).status_code == 409
    other = cl(server, OTHER)
    assert other.get('/api/workspace').get_json()['company_off_features'] == [] and other.get('/call-desk').status_code == 200
    assert riya.get('/call-desk.js').status_code == 200               # scripts used by other screens still load
    adm.post('/api/features/calldesk/company', json={'on': True})
    assert riya.get('/call-desk').status_code == 200


def test_install_never_gives_access(srv):
    server, _ = srv
    riya = cl(server, RIYA)
    have = feats(riya)
    for key in ('invoicing', 'crm', 'orgmap', 'radesk', 'ma', 'hotlist', 'teamactivity', 'newsletter'):
        assert key not in have
        assert riya.post('/api/features/' + key, json={'installed': True}).status_code == 404
    assert riya.get('/api/invoices').status_code == 403
    assert {'invoicing', 'crm', 'radesk'} <= set(feats(cl(server, ADMIN)))
    assert riya.post('/api/features/home', json={'installed': False}).status_code == 404     # core stays
    assert server.app.test_client().get('/api/features').status_code == 401


def test_a_user_sees_only_their_own_data(srv):
    server, ids = srv
    urls = ['/api/mandates', '/api/tasks', '/api/memory', '/api/memory?q=Note', '/api/talent-map/companies?q=Sharedco',
            '/api/talent-map/company?name=Sharedco&former=1', '/api/call-desk/mine', '/api/call-desk/team', '/api/wa/inbox',
            '/api/central-db/search?q=Person', '/api/market-intel/data']
    for uid, own, other in ((RIYA, 'Riya', 'Raj'), (RAJ, 'Raj', 'Riya')):
        c = cl(server, uid)
        seen = ''.join(c.get(u).get_data(as_text=True) for u in urls)
        assert own + 'Person' in seen and own + 'Note' in seen
        assert not re.search(other + '(Person|Role|Client|Note)', seen)
        assert c.get('/api/candidates/%d' % ids[other][1]).status_code == 404
        assert c.get('/api/memory/context?candidate_id=%d' % ids[other][1]).status_code == 404
    seen = ''.join(cl(server, ADMIN).get(u).get_data(as_text=True) for u in urls)
    assert 'RiyaPerson' in seen and 'RajPerson' in seen               # the probe itself can see: admins do


def test_hide_moves_my_item_into_more(srv):
    server, _ = srv
    riya, raj = cl(server, RIYA), cl(server, RAJ)
    hide = lambda c, item, on=True: c.post('/api/features/menu', json={'item': item, 'hidden': on, 'user_id': RAJ})
    assert hide(riya, 'sb-email').get_json()['more_items'] == ['sb-email']
    assert hide(riya, 'sb-jobs').get_json()['more_items'] == ['sb-email', 'sb-jobs']
    w = riya.get('/api/workspace').get_json()
    assert w['more_items'] == ['sb-email', 'sb-jobs'] and w['hidden_features'] == []      # hidden is not uninstalled
    assert raj.get('/api/workspace').get_json()['more_items'] == []
    for bad in ('sb-home', 'sb-gear', 'sb-admin', 'sb-invoicing', 'email', ''):           # always in sight, not theirs, or no item
        assert hide(riya, bad).status_code == 404
    assert riya.post('/api/features/menu', json={'item': 'sb-email'}).status_code == 400
    assert hide(riya, 'sb-email', False).get_json()['more_items'] == ['sb-jobs']
    hide(riya, 'sb-jobs', False)


def test_the_menu_script_knows_every_feature():
    with open(os.path.join(ROOT, 'features-ui.js'), encoding='utf-8') as f:
        listed = set(re.search(r"KEYS = \{\};\s*'([a-z ]+)'", f.read()).group(1).split())
    from modules.features import KEYS
    assert listed == KEYS
