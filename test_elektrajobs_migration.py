"""
Tests for the ElektraJobs take-over migration (migrate_elektrajobs.py).

Seeds a mini HireLab tenant (the platform owner) plus a second agency, runs the
migration with commit=True against a throwaway DB, and asserts:
  * ownership flips to ElektraJobs; HireLab becomes a normal tenant
  * HireLab's workspace is cloned into ElektraJobs with every internal link
    re-pointed to the cloned rows (no cross-tenant id leaks)
  * invoices / payments are NOT cloned; HireLab keeps them
  * candidate placement / financial fields are cleared on the copy
  * the other agency and HireLab's own rows are left untouched
  * CV files are duplicated; usernames are suffixed
  * integer message_id FKs and JSON id-lists are offset correctly

Run:  pytest test_elektrajobs_migration.py -q
"""
import os
import io
import json
import tempfile
import contextlib

import pytest

SRC = 801           # HireLab company id
OTHER = 802         # another agency
OFFSET = 50_000_000


@pytest.fixture(scope='module')
def seeded():
    os.environ.setdefault('DATA_DIR', tempfile.mkdtemp(prefix='elektra_'))
    with contextlib.redirect_stdout(io.StringIO()):
        import server
    import migrate_elektrajobs as mig
    # Read one row per page so the page-by-page reader is exercised fully.
    mig.READ_CHUNK = 1

    conn = server.get_db()
    conn.execute('PRAGMA busy_timeout=60000')
    now = server.ts()

    def ins(t, **kw):
        cols = ','.join(kw)
        qs = ','.join('?' * len(kw))
        conn.execute(f'INSERT INTO {t} ({cols}) VALUES ({qs})', list(kw.values()))

    # ── companies ──
    ins('companies', id=SRC, name='HireLab', status='active', plan='owner',
        billing_status='owner', created_at=now, workspace_mode='agency')
    ins('companies', id=OTHER, name='Other Agency', status='active', plan='standard',
        billing_status='active', created_at=now, workspace_mode='agency')

    # ── users ──  (HireLab super-admin + recruiter; other agency admin)
    ins('users', id=11, username='nitin', password_hash='x', display_name='Nitin',
        role='admin', status='approved', company_id=SRC, is_company_admin=1, created_at=now)
    ins('users', id=12, username='riya', password_hash='x', display_name='Riya',
        role='user', status='approved', company_id=SRC, is_company_admin=0, created_at=now)
    # other agencies are tenants: their admin is role='user' + is_company_admin
    # (only the platform owner is role='admin'), exactly as create_agency makes them
    ins('users', id=99, username='other_admin', password_hash='x', display_name='Other',
        role='user', status='approved', company_id=OTHER, is_company_admin=1, created_at=now)

    # ── global + per-tenant settings (to test materialisation) ──
    conn.execute("INSERT OR REPLACE INTO settings (key,value) VALUES ('company_name','HireLab')")
    conn.execute("INSERT OR REPLACE INTO settings (key,value) VALUES ('template_msg1','Hi from HireLab')")
    conn.execute("INSERT OR REPLACE INTO settings (key,value) VALUES ('smtp_email','hirelab@gmail.com')")

    # HireLab mail login (must NOT be cloned to ElektraJobs)
    ins('user_mail_identity', user_id=11, company_id=SRC, smtp_email='hirelab@gmail.com',
        smtp_app_password='secret', smtp_display_name='HireLab')

    # ── CRM client + contact (tenant=company_id) ──
    ins('crm_clients', id=21, company_id=SRC, name='Acme Corp', created_at=now, is_active=1,
        created_by=11, owner_user_id=11)
    ins('crm_contacts', id=31, company_id=SRC, client_id=21, name='Mr Client',
        email='client@acme.com', created_at=now, is_active=1, created_by=11)

    # ── mandates (tenant=owner_id) ──  one links to the CRM client
    ins('mandates', id=41, client='Acme Corp', role='PLC Engineer', owner_id=SRC,
        assigned_user_id=12, crm_client_id=21, spoc_contact_id=31, status='active',
        created_at=now, created_by='nitin')
    ins('mandates', id=42, client='Acme Corp', role='SCADA Lead', owner_id=SRC,
        assigned_user_id=11, status='active', created_at=now, created_by='nitin')
    ins('mandates', id=49, client='Foreign', role='Other', owner_id=OTHER,
        assigned_user_id=99, status='active', created_at=now)

    # ── candidates (tenant=owner_id) ──  one is PLACED with money on it
    ins('candidates', id=51, mandate_id=41, name='Cand A', owner_id=SRC, stage='Screening',
        phone='900001', created_at=now, created_by='riya', sourced_by=12, cv_path='candA.pdf')
    ins('candidates', id=52, mandate_id=42, name='Cand B (placed)', owner_id=SRC, stage='Placed',
        phone='900002', created_at=now, created_by='nitin', offered_ctc=1800000,
        placement_fee=150000, fee_percent=8.33, joining_date='2026-11-01',
        cv_path='candB.pdf')
    ins('candidates', id=59, mandate_id=49, name='Foreign Cand', owner_id=OTHER,
        stage='Screening', phone='900009', created_at=now)

    # real CV files on disk
    os.makedirs(server.CV_DIR, exist_ok=True)
    for fn in ('candA.pdf', 'candB.pdf'):
        with open(os.path.join(server.CV_DIR, fn), 'w') as f:
            f.write('cv-' + fn)

    # ── child-of-candidate tenant-less tables ──
    ins('work_history', id=61, candidate_id=51, company='OldCo', designation='Engg')
    ins('stage_history', id=71, candidate_id=52, from_stage='Offer', to_stage='Placed',
        created_at=now, actor_id=11)
    ins('candidate_events', id=81, candidate_id=51, event_type='note', detail='x', created_at=now)

    # ── interviews (tenant=owner_id) ──
    ins('interviews', id=91, candidate_id=51, mandate_id=41, owner_id=SRC,
        round_name='R1', status='scheduled', scheduled_at=now, created_at=now,
        interviewer_user_id=12)

    # ── reminders (tenant=owner_id, candidate_id may be 0) ──
    ins('reminders', id=101, candidate_id=51, mandate_id=41, note='call', owner_id=SRC,
        due_at=now, created_at=now, created_by=11, assigned_to=12, done=0)
    ins('reminders', id=102, candidate_id=0, mandate_id=0, note='general', owner_id=SRC,
        due_at=now, created_at=now, created_by=11, done=0)

    # ── emails (tenant=owner_id) with RFC message ids + attach_ids JSON ──
    ins('emails', id=111, owner_id=SRC, candidate_id=51, user_id=11, folder='INBOX',
        from_addr='a@b.com', to_addr='c@d.com', subject='Hi', msg_id='<abc@mail>',
        thread_id='<thr@mail>', created_at=now, attach_ids='[121]')
    ins('email_attachments', id=121, owner_id=SRC, email_id=111, direction='in',
        filename='jd.pdf', path='jd.pdf', created_at=now, user_id=11)
    os.makedirs(os.path.join(server.EMAIL_ATTACH_DIR, str(SRC)), exist_ok=True)
    with open(os.path.join(server.EMAIL_ATTACH_DIR, str(SRC), 'jd.pdf'), 'w') as f:
        f.write('attach')

    # ── chat (tenant=company_id) — exercises integer message_id FK ──
    ins('chat_channels', id=131, company_id=SRC, kind='chan', name='general',
        created_by=11, created_at=now)
    ins('chat_messages', id=141, company_id=SRC, channel_id=131, user_id=11,
        body='hello', created_at=now)
    ins('chat_reactions', id=151, message_id=141, company_id=SRC, user_id=12, emoji='👍')

    # ── campaigns (tenant=owner_id) with candidate_ids JSON list ──
    ins('campaigns', id=161, owner_id=SRC, created_by=11, name='C1', mandate_id=41,
        subject='s', body='b', candidate_ids='[51, 52]', status='draft', created_at=now)

    # ── memory_notes (has BOTH owner_id and company_id) ──
    ins('memory_notes', id=171, company_id=SRC, owner_id=SRC, scope='candidate',
        entity_id=51, title='note', content='x', created_at=now, created_by=11)

    # ── WhatsApp conversation + child messages (tenant-less child) ──
    ins('wa_conversations', id=181, company_id=SRC, candidate_id=51, mandate_id=41,
        candidate_phone='900001', status='active', created_at=now)
    ins('wa_messages', id=191, conversation_id=181, direction='in', sender='cand',
        content='hi', created_at=now)

    # ── invoices + payments (BILLING — must NOT be cloned) ──
    ins('invoices', id=201, owner_id=SRC, invoice_no='INV-1', candidate_id=52, mandate_id=42,
        client_id=21, amount=150000, created_at=now)
    ins('payments', id=211, company_id=SRC, invoice_no='INV-1', amount_inr=150000,
        period='2026-11', created_at=now)

    conn.commit()
    conn.close()

    cfg = {
        'company_name': 'ElektraJobs', 'admin_username': 'elektra_boss',
        'admin_password': 'supersecret123', 'admin_email': 'boss@elektrajobs.com',
        'admin_display': 'Elektra Boss', 'hirelab_cid': '', 'user_suffix': '_elektra',
        'offset': OFFSET, 'set_own_name': True,
    }
    return server, mig, cfg


def _db(server):
    c = server.get_db()
    c.execute('PRAGMA busy_timeout=60000')
    return c


def _count_files(root):
    n = 0
    for _d, _subs, files in os.walk(root):
        n += len(files)
    return n


def test_1_dry_run_writes_nothing(seeded):
    server, mig, cfg = seeded
    c0 = _db(server)
    before = c0.execute('SELECT COUNT(*) n FROM candidates').fetchone()['n']
    c0.close()
    cv_before = _count_files(server.CV_DIR)
    att_before = _count_files(server.EMAIL_ATTACH_DIR)
    conn = _db(server)
    rep = mig.run_migration(conn, cfg, commit=False)
    conn.close()
    assert rep['committed'] is False
    c1 = _db(server)
    after = c1.execute('SELECT COUNT(*) n FROM candidates').fetchone()['n']
    assert before == after, 'dry run must not write'
    # still the original owner, nothing demoted
    assert c1.execute('SELECT plan FROM companies WHERE id=?', (SRC,)).fetchone()['plan'] == 'owner'
    c1.close()
    # The important fix: a dry run must NOT copy any file to disk.
    assert _count_files(server.CV_DIR) == cv_before, 'dry run leaked CV files!'
    assert _count_files(server.EMAIL_ATTACH_DIR) == att_before, 'dry run leaked attachment files!'
    assert rep['_copied_paths'] == []


def test_1b_boot_needs_credentials(seeded):
    """--boot without an admin password changes nothing and says why."""
    server, mig, cfg = seeded
    bad = dict(cfg, admin_password='')
    assert mig._boot_run(bad) == 3
    c = _db(server)
    assert c.execute("SELECT COUNT(*) n FROM companies WHERE name='ElektraJobs'").fetchone()['n'] == 0
    assert c.execute('SELECT plan FROM companies WHERE id=?', (SRC,)).fetchone()['plan'] == 'owner'
    c.close()


def test_2_migration(seeded):
    server, mig, cfg = seeded
    conn = server.get_db()
    rep = mig.run_migration(conn, cfg, commit=True)
    conn.close()
    NEW = rep['elektra_company_id']
    assert rep['committed'] is True
    assert rep['hirelab_company_id'] == SRC

    c = _db(server)

    # 1) Ownership flipped.
    owners = [r['id'] for r in c.execute("SELECT id FROM companies WHERE plan='owner'")]
    assert owners == [NEW], owners
    assert c.execute('SELECT plan FROM companies WHERE id=?', (SRC,)).fetchone()['plan'] == 'standard'
    assert c.execute("SELECT COUNT(*) n FROM users WHERE company_id=? AND role='admin'",
                     (SRC,)).fetchone()['n'] == 0
    # HireLab admin demoted but still company-admin
    nit = c.execute('SELECT role,is_company_admin FROM users WHERE id=11').fetchone()
    assert nit['role'] == 'user' and nit['is_company_admin'] == 1
    # New ElektraJobs super-admin exists
    boss = c.execute("SELECT * FROM users WHERE role='admin' AND company_id=?", (NEW,)).fetchone()
    assert boss and boss['username'] == 'elektra_boss'

    # 2) Team cloned with suffixed usernames.
    el_users = {r['username'] for r in c.execute('SELECT username FROM users WHERE company_id=?', (NEW,))}
    assert 'nitin_elektra' in el_users and 'riya_elektra' in el_users
    assert 'elektra_boss' in el_users

    # 3) Candidate counts match; every link re-pointed inside ElektraJobs.
    src_cand = c.execute('SELECT COUNT(*) n FROM candidates WHERE owner_id=?', (SRC,)).fetchone()['n']
    el_cand = c.execute('SELECT COUNT(*) n FROM candidates WHERE owner_id=?', (NEW,)).fetchone()['n']
    assert src_cand == 2 and el_cand == 2
    el_mandates = {r['id'] for r in c.execute('SELECT id FROM mandates WHERE owner_id=?', (NEW,))}
    for r in c.execute('SELECT id,mandate_id FROM candidates WHERE owner_id=?', (NEW,)):
        assert r['id'] >= OFFSET
        assert r['mandate_id'] in el_mandates, 'candidate links outside ElektraJobs!'

    # mandate -> crm client/contact re-pointed
    m = c.execute('SELECT crm_client_id,spoc_contact_id,assigned_user_id FROM mandates WHERE id=?',
                  (41 + OFFSET,)).fetchone()
    assert m['crm_client_id'] == 21 + OFFSET
    assert m['spoc_contact_id'] == 31 + OFFSET
    assert m['assigned_user_id'] == 12 + OFFSET   # points to cloned Riya

    # 4) Billing NOT cloned; HireLab keeps it.
    assert c.execute('SELECT COUNT(*) n FROM invoices WHERE owner_id=?', (NEW,)).fetchone()['n'] == 0
    assert c.execute('SELECT COUNT(*) n FROM payments WHERE company_id=?', (NEW,)).fetchone()['n'] == 0
    assert c.execute('SELECT COUNT(*) n FROM invoices WHERE owner_id=?', (SRC,)).fetchone()['n'] == 1
    assert c.execute('SELECT COUNT(*) n FROM payments WHERE company_id=?', (SRC,)).fetchone()['n'] == 1

    # 5) Placement/financial cleared on the copy; HireLab original intact.
    srcB = c.execute('SELECT stage,offered_ctc,placement_fee,joining_date FROM candidates WHERE id=52').fetchone()
    assert srcB['stage'] == 'Placed' and srcB['offered_ctc'] == 1800000
    elB = c.execute('SELECT stage,offered_ctc,placement_fee,joining_date FROM candidates WHERE id=?',
                    (52 + OFFSET,)).fetchone()
    assert elB['stage'] != 'Placed'
    assert (elB['offered_ctc'] or 0) == 0
    assert (elB['placement_fee'] or 0) == 0
    assert (elB['joining_date'] or '') == ''

    # 6) Other agency completely untouched.
    assert c.execute('SELECT COUNT(*) n FROM candidates WHERE owner_id=?', (OTHER,)).fetchone()['n'] == 1
    assert c.execute('SELECT name FROM candidates WHERE id=59').fetchone()['name'] == 'Foreign Cand'
    assert c.execute('SELECT COUNT(*) n FROM mandates WHERE owner_id=?', (OTHER,)).fetchone()['n'] == 1

    # 7) HireLab rows unchanged (ids + counts).
    assert c.execute('SELECT name FROM candidates WHERE id=51').fetchone()['name'] == 'Cand A'
    assert c.execute('SELECT COUNT(*) n FROM mandates WHERE owner_id=?', (SRC,)).fetchone()['n'] == 2

    # 8) CV duplicated (new filename, file exists, content preserved).
    el_cv = c.execute('SELECT cv_path FROM candidates WHERE id=?', (51 + OFFSET,)).fetchone()['cv_path']
    assert el_cv and el_cv != 'candA.pdf'
    assert os.path.isfile(os.path.join(server.CV_DIR, el_cv))

    # 9) integer message_id FK offset correctly (chat_reactions -> chat_messages).
    react = c.execute('SELECT message_id FROM chat_reactions WHERE id=?', (151 + OFFSET,)).fetchone()
    assert react['message_id'] == 141 + OFFSET
    assert c.execute('SELECT 1 FROM chat_messages WHERE id=?', (141 + OFFSET,)).fetchone()

    # 10) email RFC message id NOT offset; attach_ids JSON offset.
    em = c.execute('SELECT msg_id,attach_ids,candidate_id FROM emails WHERE id=?', (111 + OFFSET,)).fetchone()
    assert em['msg_id'] == '<abc@mail>'
    assert json.loads(em['attach_ids']) == [121 + OFFSET]
    assert em['candidate_id'] == 51 + OFFSET

    # 11) campaign candidate_ids JSON list offset.
    camp = c.execute('SELECT candidate_ids FROM campaigns WHERE id=?', (161 + OFFSET,)).fetchone()
    assert json.loads(camp['candidate_ids']) == [51 + OFFSET, 52 + OFFSET]

    # 12) memory_notes BOTH owner_id and company_id set to new tenant.
    mn = c.execute('SELECT owner_id,company_id,entity_id FROM memory_notes WHERE id=?',
                   (171 + OFFSET,)).fetchone()
    assert mn['owner_id'] == NEW and mn['company_id'] == NEW
    assert mn['entity_id'] == 51 + OFFSET

    # 13) WhatsApp child message cloned and re-linked.
    wam = c.execute('SELECT conversation_id FROM wa_messages WHERE id=?', (191 + OFFSET,)).fetchone()
    assert wam['conversation_id'] == 181 + OFFSET
    assert c.execute('SELECT 1 FROM wa_conversations WHERE id=? AND company_id=?',
                     (181 + OFFSET, NEW)).fetchone()

    # 14) general reminder (candidate_id=0) keeps 0, not offset.
    rem = c.execute('SELECT candidate_id FROM reminders WHERE id=?', (102 + OFFSET,)).fetchone()
    assert rem['candidate_id'] == 0

    # 15) HireLab settings materialised; ElektraJobs gets its OWN agency name.
    assert c.execute("SELECT value FROM tenant_settings WHERE company_id=? AND key='company_name'",
                     (SRC,)).fetchone()['value'] == 'HireLab'
    assert c.execute("SELECT value FROM tenant_settings WHERE company_id=? AND key='company_name'",
                     (NEW,)).fetchone()['value'] == 'ElektraJobs'   # set_own_name ON by default

    # 15b) Mail login NOT carried into ElektraJobs (clean mail slate), but
    #      HireLab keeps its own.
    assert c.execute("SELECT value FROM tenant_settings WHERE company_id=? AND key='smtp_email'",
                     (SRC,)).fetchone()['value'] == 'hirelab@gmail.com'
    assert c.execute("SELECT COUNT(*) n FROM tenant_settings WHERE company_id=? AND key='smtp_email'",
                     (NEW,)).fetchone()['n'] == 0
    assert c.execute('SELECT COUNT(*) n FROM user_mail_identity WHERE company_id=?',
                     (NEW,)).fetchone()['n'] == 0
    assert c.execute('SELECT COUNT(*) n FROM user_mail_identity WHERE company_id=?',
                     (SRC,)).fetchone()['n'] == 1

    # 16) invariant checker is happy.
    vc = _db(server)
    assert mig.verify(vc, cfg) == []
    vc.close()
    c.close()


def test_4_share_files_mode(seeded):
    """In share mode _dup_file copies nothing and the row keeps the original
    file name (both tenants point at the same physical file)."""
    server, mig, cfg = seeded
    os.makedirs(server.CV_DIR, exist_ok=True)
    src = os.path.join(server.CV_DIR, 'shareme.pdf')
    with open(src, 'w') as f:
        f.write('original')
    before = _count_files(server.CV_DIR)

    rep = {'files_copied': 0, 'files_shared': 0, 'files_missing': [],
           'files_error': [], '_copied_paths': []}
    # share=True → keep original name, write nothing new.
    out = mig._dup_file(server.CV_DIR, server.CV_DIR, 'shareme.pdf', rep,
                        'candidate.cv_path', True, share=True)
    assert out == 'shareme.pdf'
    assert rep['files_shared'] == 1 and rep['files_copied'] == 0
    assert _count_files(server.CV_DIR) == before, 'share mode must not copy'

    # share=False + commit → a real new copy is made and tracked.
    out2 = mig._dup_file(server.CV_DIR, server.CV_DIR, 'shareme.pdf', rep,
                         'candidate.cv_path', True, share=False)
    assert out2 != 'shareme.pdf'
    assert rep['files_copied'] == 1 and len(rep['_copied_paths']) == 1
    assert os.path.isfile(os.path.join(server.CV_DIR, out2))
    # cleanup what this test created
    os.remove(os.path.join(server.CV_DIR, out2))
    os.remove(src)


def test_3_cleanup_orphans(seeded):
    """After a successful migration, --cleanup-orphans must remove only the
    bare-uuid duplicate files that NO DB row references, and must keep both
    real app files and the migration's referenced duplicates."""
    server, mig, cfg = seeded

    # A fake orphan (looks exactly like a migration copy, referenced by nobody).
    orphan = os.path.join(server.CV_DIR, '0123456789abcdef0123456789abcdef.pdf')
    with open(orphan, 'w') as f:
        f.write('orphan-junk-should-be-deleted')

    # A real app-named CV (underscore / 'c<id>_' prefix) — must NOT be touched
    # even though no row references it.
    realish = os.path.join(server.CV_DIR, 'c99_20261210120000.pdf')
    with open(realish, 'w') as f:
        f.write('real-named-keep-me')

    # The migration's own duplicated CV (bare-uuid name) IS referenced by an
    # ElektraJobs candidate row — must be KEPT.
    conn = _db(server)
    el_cv = conn.execute('SELECT cv_path FROM candidates WHERE id=?',
                         (51 + OFFSET,)).fetchone()['cv_path']

    # Preview changes nothing.
    n, _b = mig.cleanup_orphans(conn, delete=False)
    assert os.path.isfile(orphan), 'preview must not delete'
    assert n >= 1

    # Delete removes the orphan only.
    n2, _b2 = mig.cleanup_orphans(conn, delete=True)
    conn.close()
    assert not os.path.isfile(orphan), 'orphan should be gone'
    assert os.path.isfile(realish), 'real-named file must be kept'
    assert os.path.isfile(os.path.join(server.CV_DIR, el_cv)), 'referenced dup must be kept'
    assert n2 >= 1


def test_5_boot_already_applied_is_noop(seeded):
    """After the migration, a boot run (env still set) does nothing."""
    server, mig, cfg = seeded
    c = _db(server)
    n_before = c.execute('SELECT COUNT(*) n FROM companies').fetchone()['n']
    c.close()
    assert mig._boot_run(dict(cfg)) == 0
    c = _db(server)
    assert c.execute('SELECT COUNT(*) n FROM companies').fetchone()['n'] == n_before
    c.close()


def test_6_gunicorn_hook_is_noop_when_off(monkeypatch):
    """The gunicorn start-up hook does nothing unless explicitly switched on."""
    import importlib.util
    import boot_migrate
    monkeypatch.delenv('ELEKTRA_MIGRATE_ON_BOOT', raising=False)
    assert boot_migrate.enabled() is False
    assert boot_migrate.run() is None
    here = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location('gconf', os.path.join(here, 'gunicorn.conf.py'))
    gconf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gconf)
    gconf.on_starting(None)   # must not raise
