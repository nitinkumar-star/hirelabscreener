#!/usr/bin/env python3
"""
ElektraJobs take-over migration  (one-time, run on the live DB after a backup)
==============================================================================

What this does
--------------
1. Creates a brand-new tenant **ElektraJobs** and makes it the single
   platform owner / super-admin (company.plan='owner', a new user role='admin').
2. **Demotes HireLab** from platform owner to a normal, never-expiring tenant
   (plan='standard'); its old super-admin login(s) become ordinary
   company-admins of the HireLab workspace (role 'user', is_company_admin=1).
   HireLab keeps ALL of its data, including its invoices/billing, so old
   billing can still be claimed.
3. **Clones HireLab's whole workspace into ElektraJobs in parallel** — the
   team (with new usernames), candidates, jobs/mandates, clients, submissions,
   interviews, pipeline, emails, campaigns, chat, tasks, WhatsApp, etc. — every
   tenant-scoped table, EXCEPT the invoice / finance / billing tables.
   CV and attachment files are duplicated on disk.
4. On the ElektraJobs copy only, candidate **placement / financial fields are
   cleared** and any 'placed'/'joined' stage is reset, so no placement or
   billing shows for ElektraJobs. All of that stays with HireLab.

Nothing in HireLab's rows is deleted or renumbered. Other agencies (tenants)
are never touched.

How the clone keeps links correct
---------------------------------
Every cloned row gets a NEW primary key = old_id + ID_OFFSET, and every
integer column that references another cloned row (candidate_id, mandate_id,
client_id, user_id, …) gets the SAME +ID_OFFSET. Because the offset is uniform
and larger than any existing id, the copied workspace is internally consistent
and cannot collide with, or point at, any other tenant's rows. The tenant
column (owner_id / company_id) is set to ElektraJobs' new company id (not
offset).

Usage
-----
    # 1. BACK UP THE DB FIRST (there is a Backup.bat / backups/ folder).
    # 2. Dry run (default) — prints a full plan, writes NOTHING:
    python3 migrate_elektrajobs.py

    # 3. Apply for real:
    ELEKTRA_ADMIN_USERNAME=elektra_admin \
    ELEKTRA_ADMIN_PASSWORD='choose-a-strong-one' \
    ELEKTRA_ADMIN_EMAIL=you@elektrajobs.com \
    python3 migrate_elektrajobs.py --commit

    # 4. Re-check invariants on the live DB any time:
    python3 migrate_elektrajobs.py --verify-only

Config (environment variables)
------------------------------
    ELEKTRA_COMPANY_NAME   default "ElektraJobs"
    ELEKTRA_ADMIN_USERNAME required for --commit
    ELEKTRA_ADMIN_PASSWORD required for --commit (min 8 chars)
    ELEKTRA_ADMIN_EMAIL    optional (for password reset)
    ELEKTRA_ADMIN_DISPLAY  optional (defaults to the company name)
    HIRELAB_COMPANY_ID     optional; auto-detected (the current plan='owner')
    USER_SUFFIX            default "_elektra"  (appended to cloned usernames)
    ID_OFFSET              default 50000000
"""

import os
import io
import re
import sys
import json
import uuid
import shutil
import secrets
import argparse
import contextlib

# Import the app so we reuse its DB path, dirs, schema and helpers. Importing
# builds/upgrades the schema for the configured DATA_DIR; it must NOT reach the
# network, so neutralise SMTP/IMAP exactly like the test-suite does.
# Never start the app's background worker threads inside the migration
# process: they compete for the database lock and stall the clone.
os.environ.setdefault('HIRELAB_NO_WORKERS', '1')
with contextlib.redirect_stdout(io.StringIO()):
    import server  # noqa: E402

try:
    import smtplib
    import imaplib

    def _no_net(*a, **k):
        raise ConnectionRefusedError('network disabled during migration')
    smtplib.SMTP = smtplib.SMTP_SSL = _no_net  # type: ignore
    imaplib.IMAP4_SSL = _no_net  # type: ignore
except Exception:
    pass


# ───────────────────────────── configuration ──────────────────────────────

def load_config():
    return {
        'company_name':  os.environ.get('ELEKTRA_COMPANY_NAME', 'ElektraJobs').strip() or 'ElektraJobs',
        'admin_username': os.environ.get('ELEKTRA_ADMIN_USERNAME', '').strip().lower(),
        'admin_password': os.environ.get('ELEKTRA_ADMIN_PASSWORD', ''),
        'admin_email':   os.environ.get('ELEKTRA_ADMIN_EMAIL', '').strip().lower(),
        'admin_display': os.environ.get('ELEKTRA_ADMIN_DISPLAY', '').strip(),
        'hirelab_cid':   os.environ.get('HIRELAB_COMPANY_ID', '').strip(),
        'user_suffix':   os.environ.get('USER_SUFFIX', '_elektra'),
        'offset':        int(os.environ.get('ID_OFFSET', '50000000')),
        # If set, the ElektraJobs tenant's own agency name / signature company
        # (used in its outgoing candidate e-mails) is set to the ElektraJobs
        # name instead of the cloned "HireLab". The app's product branding is
        # unaffected either way.
        'set_own_name':  os.environ.get('ELEKTRA_SET_OWN_NAME', '1').strip().lower()
                         in ('1', 'true', 'yes', 'on'),
        # Lite mode: skip the big, regenerable AI search indexes (vector blobs
        # and inline candidate embeddings). Saves a lot of disk; ElektraJobs
        # rebuilds them automatically. Set via --lite or ELEKTRA_LITE=1.
        'lite':          os.environ.get('ELEKTRA_LITE', '').strip().lower()
                         in ('1', 'true', 'yes', 'on'),
        # Share-files mode: do NOT duplicate CV / attachment files on disk —
        # the ElektraJobs rows reference the very same physical files as
        # HireLab. Both tenants belong to the same owner, so this is safe and
        # avoids needing ~3 GB of extra disk. Set via --share-files or
        # ELEKTRA_SHARE_FILES=1.
        'share_files':   os.environ.get('ELEKTRA_SHARE_FILES', '').strip().lower()
                         in ('1', 'true', 'yes', 'on'),
    }


# Big, regenerable AI search indexes — skipped in --lite mode.
VECTOR_TABLES = {'candidate_vectors', 'mandate_vectors', 'vec_chunks'}
# Inline embedding columns blanked (per candidate) in --lite mode.
EMBED_BLANK_COLS = {
    'embedding': None, 'embedding_vec': None, 'embedding_text': None,
    'embedded_at': None, 'embedding_status': '',
}


# Tables that are shared platform-wide (no tenant) — never cloned.
GLOBAL_TABLES = {
    'settings', 'todo_auto_state', 'domain_lexicon',
    'rkg_entities', 'rkg_edges', 'rkg_aliases',
    'sqlite_sequence',
}

# Invoice / finance / billing — stays only with HireLab, never cloned.
BILLING_TABLES = {
    'invoices', 'payments', 'expenses', 'api_usage', 'online_orders',
    'crm_client_gstins',
    'finance_budget', 'finance_client', 'finance_freelancer_rate',
    'finance_insight', 'finance_invoice_meta', 'finance_recurring',
    'finance_settings', 'job_pulse_fee',
}

# Per-user transient security / device rows — not real workspace data.
SKIP_TABLES = {
    'password_resets',   # one-time reset tokens
    'devices',           # FCM push tokens tied to physical installs of old users
    'companies',         # handled explicitly (ElektraJobs is created, not copied)
    'users',             # handled explicitly (cloned with new usernames)
}

# Mail CONNECTION / sync state — NOT cloned, so ElektraJobs starts with a clean
# mail slate and connects its own Gmail later (HireLab keeps its own). Candidate
# e-mail HISTORY (emails / email_messages / email_attachments) is still cloned.
MAIL_SKIP_TABLES = {
    'user_mail_identity', 'mail_sync_status', 'mail_mirror_state',
    'mail_gmail_ops', 'mail_backfill_queue',
}

# Mail credential / sync settings keys that must NOT be copied into ElektraJobs'
# tenant_settings (otherwise it would inherit HireLab's Gmail/IMAP/SES login).
MAIL_SETTING_KEYS = {
    'smtp_email', 'smtp_app_password', 'smtp_display_name',
    'imap_host', 'imap_enabled', 'imap_last_uid',
    'email_transport', 'ses_region', 'ses_smtp_user', 'ses_smtp_password',
    'ses_from_email', 'ses_from_name', 'ses_reply_to', 'ses_topic_arn',
    'ses_warmup_start',
}

# Tenant-less child tables: cloned by following a parent key into the set of
# already-selected source ids.   table -> (child_key_column, parent_name)
CHILD_OF = {
    'candidate_events':   ('candidate_id', 'candidate'),
    'candidate_vectors':  ('candidate_id', 'candidate'),
    'work_history':       ('candidate_id', 'candidate'),
    'stage_history':      ('candidate_id', 'candidate'),
    'parse_corrections':  ('candidate_id', 'candidate'),
    'embedding_jobs':     ('candidate_id', 'candidate'),
    'mandate_vectors':    ('mandate_id',   'mandate'),
    'mandate_usage':      ('mandate_id',   'mandate'),
    'wa_messages':        ('conversation_id', 'wa_conversation'),
    'bd_field_values':    ('field_id',    'bd_custom_field'),
}

# Columns that look like ids but must NEVER be offset (text headers, external
# references, hashes, secrets, cross-tenant provenance).
# NOTE: 'message_id' is deliberately NOT here. In chat/interview/WA tables it is
# an integer FK to a cloned row (must be offset); in e-mail tables it is an RFC
# Message-ID header (non-numeric), which the positive-integer check leaves alone.
DENY_OFFSET = {
    'msg_id', 'reply_to_msg_id', 'in_reply_to', 'thread_id',
    'wa_thread_id', 'wa_message_id', 'cf_subscription_id', 'payment_id',
    'gateway_ref', 'naukri_ref', 'dedup_key', 'source_key', 'client_key',
    'person_key', 'name_key', 'email_key', 'card_key', 'card_hash', 'job_hash',
    'text_hash', 'source_hash', 'input_hash', 'prompt_hash', 'chash',
    'update_token', 'manage_token', 'token', 'wa_inbound_token', 'ext_key',
    'manager_ext_key', 'dm_key', 'gm_thrid', 'gm_uid', 'gm_labels', 'gm_cat',
    'copied_from', 'order_id', 'batch', 'period_key', 'article_key',
    'field_key', 'cycle_key',
}

# Extra integer user-reference columns that do not end in _id or _by.
EXTRA_REF_COLS = {'assigned_to'}

# Token-like columns regenerated on the clone to avoid global-unique clashes.
TOKEN_COLS = {'token', 'manage_token', 'update_token', 'wa_inbound_token'}

# TEXT columns holding a JSON list of ids that must each be offset.
#   (table, column) -> kind   (kind is informational)
JSON_ID_LIST_COLS = {
    ('campaigns', 'candidate_ids'): 'candidate',
    ('client_submissions', 'candidate_ids'): 'candidate',
    ('talent_profiles', 'record_ids'): 'candidate',
    ('emails', 'attach_ids'): 'email_attachment',
    ('job_pulse_settings', 'digest_recruiters'): 'user',
}

# Candidate placement / financial fields cleared on the ElektraJobs copy.
CANDIDATE_FINANCIAL_CLEAR = {
    'placement_fee': 0, 'offered_ctc': 0, 'fee_percent': 0, 'ctc_offered': '',
    'joining_date': '', 'offer_date': '', 'guarantee_days': 0,
    'replacement_flag': 0, 'billing_notes': '',
}
# Stages that mean "placed" — reset to a neutral earlier stage on the copy.
PLACED_STAGES = {'placed', 'joined'}
RESET_STAGE_TO = 'Offer'   # neutral stage shown instead of placed/joined


# ─────────────────────────────── helpers ──────────────────────────────────

def _conn():
    c = server.get_db()
    c.row_factory = __import__('sqlite3').Row
    return c


# Rows are read a page at a time so a big table never sits in memory at once.
READ_CHUNK = 500


def _paged(conn, table, where, params=()):
    """Yield the rows of `table` matching `where`, one page at a time, on the
    SAME connection that does the writing.

    The live database uses journal_mode=DELETE: a second, reading connection
    would hold a shared lock that stops the writer from ever flushing its
    pages — the clone then stalls ("database is locked") and its unflushed
    pages pile up in RAM. Each page here is a complete, short query (no open
    cursor while we insert), keyed on rowid, and bounded by the highest rowid
    that existed before cloning started, so rows we insert are never re-read."""
    hi = conn.execute(f'SELECT MAX(rowid) AS m FROM {table}').fetchone()['m']
    if hi is None:
        return
    last = -(2 ** 63)
    while True:
        rows = conn.execute(
            f'SELECT rowid AS _mig_rid, * FROM {table} WHERE ({where}) '
            f'AND rowid > ? AND rowid <= ? ORDER BY rowid LIMIT {int(READ_CHUNK)}',
            (*params, last, hi)).fetchall()
        if not rows:
            return
        for row in rows:
            yield row
        last = rows[-1]['_mig_rid']


def _cols(conn, table):
    """Return [(name, type, pk_order)] for a table."""
    return [(r['name'], (r['type'] or '').upper(), r['pk'])
            for r in conn.execute(f'PRAGMA table_info({table})').fetchall()]


def _tenant_col(colnames):
    if 'owner_id' in colnames:
        return 'owner_id'
    if 'company_id' in colnames:
        return 'company_id'
    return None


def _is_ref_col(col):
    if col in ('owner_id', 'company_id'):
        return False
    if col in DENY_OFFSET:
        return False
    return col == 'id' or col.endswith('_id') or col.endswith('_by') or col in EXTRA_REF_COLS


def _offset_scalar(v, offset):
    """Offset a single id value if it is a positive integer (int or digit str)."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v + offset if v > 0 else v
    if isinstance(v, str) and v.isdigit():
        iv = int(v)
        return str(iv + offset) if iv > 0 else v
    return v


def _offset_json_ids(raw, offset):
    """Offset every positive int inside a JSON list stored as text."""
    if raw is None or raw == '':
        return raw
    try:
        data = json.loads(raw)
    except Exception:
        return raw
    if not isinstance(data, list):
        return raw
    out = []
    for x in data:
        if isinstance(x, bool):
            out.append(x)
        elif isinstance(x, int) and x > 0:
            out.append(x + offset)
        elif isinstance(x, str) and x.isdigit() and int(x) > 0:
            out.append(str(int(x) + offset))
        else:
            out.append(x)
    return json.dumps(out)


# ───────────────────────────── discovery ──────────────────────────────────

def detect_hirelab(conn, cfg):
    if cfg['hirelab_cid']:
        cid = int(cfg['hirelab_cid'])
        row = conn.execute('SELECT * FROM companies WHERE id=?', (cid,)).fetchone()
        if not row:
            raise SystemExit(f'HIRELAB_COMPANY_ID={cid} not found in companies.')
        return row
    owners = conn.execute(
        "SELECT * FROM companies WHERE plan='owner' OR billing_status='owner' ORDER BY id"
    ).fetchall()
    if len(owners) == 1:
        return owners[0]
    if not owners:
        raise SystemExit("No owner company found (plan='owner'). "
                         "Set HIRELAB_COMPANY_ID to choose one.")
    ids = ', '.join(str(o['id']) for o in owners)
    raise SystemExit(f'Multiple owner companies ({ids}). Set HIRELAB_COMPANY_ID.')


def max_id_in_db(conn):
    hi = 0
    for t in [r['name'] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]:
        if t.startswith('sqlite_'):
            continue
        cols = [c[0] for c in _cols(conn, t)]
        if 'id' in cols:
            r = conn.execute(f'SELECT MAX(id) m FROM {t}').fetchone()
            if r and r['m']:
                hi = max(hi, int(r['m']))
    for c in ('companies', 'users'):
        r = conn.execute(f'SELECT MAX(id) m FROM {c}').fetchone()
        if r and r['m']:
            hi = max(hi, int(r['m']))
    return hi


def unique_username(conn, base, taken):
    name = base
    n = 1
    while name in taken or conn.execute(
            'SELECT 1 FROM users WHERE username=?', (name,)).fetchone():
        n += 1
        name = f'{base}{n}'
    taken.add(name)
    return name


# ───────────────────────────── file copy ──────────────────────────────────

# A migration-made duplicate is named with a bare uuid4().hex (32 lowercase
# hex chars) plus the original extension — NO underscore, no 'c<id>_' prefix.
# Real app files never look like this: CVs are 'c<id>_<timestamp>.ext' and
# e-mail attachments are '<uuid>_<filename>'. So this fingerprint uniquely
# identifies this migration's own copies and is used by --cleanup-orphans.
ORPHAN_RE = re.compile(r'^[0-9a-f]{32}(\.[^./\\]+)?$')


def _dup_file(src_dir, dst_dir, stored, report, label, commit, share=False):
    """Copy src_dir/stored to a fresh name in dst_dir; return the new stored
    value. On a DRY RUN nothing is written to disk — we only predict the new
    name so the (rolled-back) INSERT stays valid. On COMMIT every copied path
    is recorded in report['_copied_paths'] so a later failure can delete them
    instead of leaving orphans behind. On any problem keep the original.

    In SHARE mode nothing is copied at all: the cloned row keeps the original
    stored value, so both tenants point at the same physical file."""
    if not stored:
        return stored
    if share:
        report['files_shared'] += 1
        return stored
    try:
        src = os.path.join(src_dir, os.path.basename(str(stored)))
        if not os.path.isfile(src):
            report['files_missing'].append(f'{label}: {stored}')
            return stored
        ext = os.path.splitext(str(stored))[1]
        new_name = f'{uuid.uuid4().hex}{ext}'
        if not commit:
            # Dry run: do NOT touch the disk. Just report that it would copy.
            report['files_copied'] += 1
            return new_name
        os.makedirs(dst_dir, exist_ok=True)
        dest = os.path.join(dst_dir, new_name)
        shutil.copyfile(src, dest)
        report['_copied_paths'].append(dest)
        report['files_copied'] += 1
        return new_name
    except Exception as e:  # pragma: no cover - defensive
        report['files_error'].append(f'{label}: {stored}: {e}')
        return stored


# ───────────────────────────── migration ──────────────────────────────────

def _cleanup_copied(report):
    """Delete files this run copied to disk (used when a commit fails part-way,
    so we never leave orphaned duplicates behind)."""
    removed = 0
    for p in report.get('_copied_paths', []):
        try:
            if os.path.isfile(p):
                os.remove(p)
                removed += 1
        except Exception:
            pass
    if removed:
        print(f'[rollback] removed {removed} partly-copied file(s) to avoid orphans.')
    report['_copied_paths'] = []
    return removed


def run_migration(conn, cfg, *, commit, _report_sink=None):
    offset = cfg['offset']
    share = bool(cfg.get('share_files'))
    report = {
        'offset': offset, 'tables': {}, 'users_cloned': 0,
        'files_copied': 0, 'files_shared': 0, 'files_missing': [], 'files_error': [],
        '_copied_paths': [],
        'skipped_billing': sorted(BILLING_TABLES), 'warnings': [],
    }
    # Expose the report immediately so a caller can clean up copied files if we
    # raise part-way through a commit.
    if _report_sink is not None:
        _report_sink['report'] = report

    # Idempotency guard: never run twice (that would create a second owner and
    # clone the already-cloned data).
    dup = conn.execute('SELECT id FROM companies WHERE name=?',
                       (cfg['company_name'],)).fetchone()
    if dup:
        raise SystemExit(
            f'A company named "{cfg["company_name"]}" already exists (id={dup["id"]}). '
            'The migration appears to have been applied already — aborting to '
            'avoid duplicates. (Use a backup if you need to re-run.)')

    hirelab = detect_hirelab(conn, cfg)
    SRC = hirelab['id']
    report['hirelab_company_id'] = SRC
    report['hirelab_name'] = hirelab['name']

    hi = max_id_in_db(conn)
    report['max_existing_id'] = hi
    if hi >= offset:
        raise SystemExit(f'ID_OFFSET={offset} too small; max existing id is {hi}. '
                         f'Raise ID_OFFSET above {hi}.')

    # Automatic safety backup before any write (commit runs only).
    if commit:
        report['backup_path'] = _safe_backup()

    conn.execute('PRAGMA foreign_keys=OFF')
    conn.execute('PRAGMA busy_timeout=60000')
    conn.execute('BEGIN IMMEDIATE')

    # 1) ElektraJobs company (new platform owner).
    ws_mode = hirelab['workspace_mode'] if 'workspace_mode' in hirelab.keys() else 'agency'
    cur = conn.execute(
        "INSERT INTO companies (name,status,plan,billing_status,created_at,"
        "token_cap,user_limit,workspace_mode,paid_until) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (cfg['company_name'], 'active', 'owner', 'owner', server.ts(),
         0, 0, ws_mode, '2099-12-31'))
    NEW_CID = cur.lastrowid
    report['elektra_company_id'] = NEW_CID

    # 2) ElektraJobs super-admin (brand-new login).
    if commit:
        if not cfg['admin_username'] or len(cfg['admin_password']) < 8:
            raise SystemExit('ELEKTRA_ADMIN_USERNAME and an 8+ char '
                             'ELEKTRA_ADMIN_PASSWORD are required for --commit.')
    admin_user = cfg['admin_username'] or 'elektra_admin'
    admin_pw = cfg['admin_password'] or secrets.token_urlsafe(12)
    taken = set()
    admin_user = unique_username(conn, admin_user, taken)
    conn.execute(
        'INSERT INTO users (username,password_hash,display_name,role,created_at,'
        'status,company_name,company_id,is_company_admin,email) '
        'VALUES (?,?,?,?,?,?,?,?,1,?)',
        (admin_user, server.hash_password(admin_pw),
         cfg['admin_display'] or cfg['company_name'], 'admin', server.ts(),
         'approved', cfg['company_name'], NEW_CID, cfg['admin_email']))
    report['elektra_admin_username'] = admin_user

    # 3) Materialise HireLab's effective tenant settings from the global rows
    #    (so HireLab keeps its config once it is no longer the owner, and the
    #    clone below gives ElektraJobs an explicit, isolated copy).
    mat = 0
    for key in sorted(server.TENANT_SETTINGS):
        has = conn.execute(
            'SELECT 1 FROM tenant_settings WHERE company_id=? AND key=?',
            (SRC, key)).fetchone()
        if has:
            continue
        g = conn.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        if g is not None and g['value'] not in (None, ''):
            conn.execute(
                'INSERT OR REPLACE INTO tenant_settings (company_id,key,value) '
                'VALUES (?,?,?)', (SRC, key, g['value']))
            mat += 1
    report['hirelab_settings_materialised'] = mat

    # 4) Clone the team (users) with new usernames.
    src_users = conn.execute(
        'SELECT * FROM users WHERE company_id=?', (SRC,)).fetchall()
    for u in src_users:
        new_un = unique_username(conn, (u['username'] or f'user{u["id"]}') + cfg['user_suffix'], taken)
        cols = [c[0] for c in _cols(conn, 'users')]
        vals = {}
        for c in cols:
            v = u[c]
            if c == 'id':
                v = u['id'] + offset
            elif c == 'company_id':
                v = NEW_CID
            elif c == 'username':
                v = new_un
            elif c == 'company_name':
                v = cfg['company_name']
            elif c == 'role':
                v = 'user' if (u['role'] == 'admin') else u['role']
            vals[c] = v
        _insert(conn, 'users', vals)
        report['users_cloned'] += 1

    # 5) Gather the source id sets needed for tenant-less child tables.
    src_candidate_ids = {r['id'] for r in conn.execute(
        'SELECT id FROM candidates WHERE owner_id=?', (SRC,))}
    src_mandate_ids = {r['id'] for r in conn.execute(
        'SELECT id FROM mandates WHERE owner_id=?', (SRC,))}
    src_conv_ids = {r['id'] for r in conn.execute(
        'SELECT id FROM wa_conversations WHERE company_id=?', (SRC,))}
    src_bdfield_ids = {r['id'] for r in conn.execute(
        'SELECT id FROM bd_custom_fields WHERE company_id=?', (SRC,))}
    parent_sets = {
        'candidate': src_candidate_ids, 'mandate': src_mandate_ids,
        'wa_conversation': src_conv_ids, 'bd_custom_field': src_bdfield_ids,
    }
    # Keep the parent ids in temp tables so child tables can be filtered with a
    # sub-select (a literal "IN (?,?,…)" breaks past SQLite's variable limit
    # when a workspace has tens of thousands of candidates).
    for pname, pids in parent_sets.items():
        conn.execute(f'CREATE TEMP TABLE IF NOT EXISTS _mig_p_{pname} '
                     '(id INTEGER PRIMARY KEY)')
        conn.execute(f'DELETE FROM temp._mig_p_{pname}')
        conn.executemany(f'INSERT OR IGNORE INTO temp._mig_p_{pname} (id) VALUES (?)',
                         [(i,) for i in pids])

    # 6) Walk every table and clone the HireLab rows.
    all_tables = [r['name'] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
        if not r['name'].startswith('sqlite_')]

    # Source rows are read page by page (see _paged) on this same connection.
    for t in all_tables:
        if (t in GLOBAL_TABLES or t in BILLING_TABLES or t in SKIP_TABLES
                or t in MAIL_SKIP_TABLES):
            continue
        if cfg.get('lite') and t in VECTOR_TABLES:
            report['tables'][t] = 0
            continue
        colinfo = _cols(conn, t)
        colnames = [c[0] for c in colinfo]
        tcol = _tenant_col(colnames)

        if tcol:
            rows = _paged(conn, t, f'{tcol}=?', (SRC,))
        elif t in CHILD_OF:
            key, parent = CHILD_OF[t]
            ids = parent_sets.get(parent, set())
            if not ids:
                report['tables'][t] = 0
                continue
            rows = _paged(conn, t, f'{key} IN (SELECT id FROM temp._mig_p_{parent})')
        else:
            # Tenant-less, not a known child, not global — skip and flag.
            report['warnings'].append(f'skipped unmapped tenant-less table: {t}')
            continue

        n = 0
        for row in rows:
            # Do not carry HireLab's mail login/sync into ElektraJobs.
            if t == 'tenant_settings' and row['key'] in MAIL_SETTING_KEYS:
                continue
            vals = {}
            for c in colnames:
                v = row[c]
                if c in ('owner_id', 'company_id'):
                    v = NEW_CID               # both mean the tenant id
                elif (t, c) in JSON_ID_LIST_COLS:
                    v = _offset_json_ids(v, offset)
                elif c in TOKEN_COLS and v:
                    v = secrets.token_hex(16)
                elif _is_ref_col(c):
                    v = _offset_scalar(v, offset)
                vals[c] = v

            # Candidate copy: wipe placement / financial info for ElektraJobs.
            if t == 'candidates':
                for fcol, blank in CANDIDATE_FINANCIAL_CLEAR.items():
                    if fcol in vals:
                        vals[fcol] = blank
                if str(vals.get('stage', '')).strip().lower() in PLACED_STAGES:
                    vals['stage'] = RESET_STAGE_TO
                if cfg.get('lite'):
                    for ecol, blank in EMBED_BLANK_COLS.items():
                        if ecol in vals:
                            vals[ecol] = blank
                vals['cv_path'] = _dup_file(server.CV_DIR, server.CV_DIR,
                                            vals.get('cv_path'), report,
                                            'candidate.cv_path', commit, share)
            elif t == 'submissions':
                vals['cv_path'] = _dup_file(server.CV_DIR, server.CV_DIR,
                                            vals.get('cv_path'), report,
                                            'submission.cv_path', commit, share)
            elif t == 'crm_attachments':
                vals['stored_name'] = _dup_file(server.CRM_FILES_DIR, server.CRM_FILES_DIR,
                                                vals.get('stored_name'), report,
                                                'crm_attachment.stored_name', commit, share)
            elif t == 'email_attachments':
                # files live in EMAIL_ATTACH_DIR/<owner_id>/ — copy from the
                # HireLab subdir into the new ElektraJobs owner subdir. In share
                # mode the row keeps the original path (same physical file).
                vals['path'] = _dup_file(
                    os.path.join(server.EMAIL_ATTACH_DIR, str(SRC)),
                    os.path.join(server.EMAIL_ATTACH_DIR, str(NEW_CID)),
                    vals.get('path'), report, 'email_attachment.path', commit, share)

            _insert(conn, t, vals)
            n += 1
        report['tables'][t] = n

    # 6b) Give ElektraJobs its own agency name in outgoing e-mails (the app's
    #     product branding stays "HireLab" regardless). On by default.
    if cfg.get('set_own_name'):
        for key in ('company_name', 'sig_company'):
            conn.execute(
                'INSERT OR REPLACE INTO tenant_settings (company_id,key,value) '
                'VALUES (?,?,?)', (NEW_CID, key, cfg['company_name']))
        report['elektra_own_name_set'] = True
    report['mail_connection_cloned'] = False  # ElektraJobs starts mail-clean

    # 7) Demote HireLab to a normal, never-expiring tenant.
    conn.execute(
        "UPDATE companies SET plan='standard', billing_status='active', "
        "paid_until='2099-12-31' WHERE id=?", (SRC,))
    demoted = conn.execute(
        "UPDATE users SET role='user', is_company_admin=1 "
        "WHERE company_id=? AND role='admin'", (SRC,)).rowcount
    report['hirelab_admins_demoted'] = demoted

    if commit:
        conn.execute('COMMIT')
    else:
        conn.execute('ROLLBACK')
    report['committed'] = bool(commit)
    return report


def _safe_backup():
    """Write a WAL-consistent snapshot of the live DB into the backups folder
    before the migration touches anything. Aborts the whole run on failure."""
    import sqlite3 as _sq
    import datetime as _dt
    os.makedirs(server.BAK_DIR, exist_ok=True)
    stamp = _dt.datetime.now().strftime('%Y%m%d_%H%M%S')
    dest = os.path.join(server.BAK_DIR, f'pre_elektra_backup_{stamp}.db')
    try:
        src = _sq.connect(server.DB_PATH, timeout=60)
        dst = _sq.connect(dest)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
    except Exception as e:
        raise SystemExit(f'Backup failed ({e}); aborting without any changes. '
                         'Fix disk space / permissions and retry.')
    print(f'[backup] safe copy written: {dest}')
    return dest


def _insert(conn, table, vals):
    cols = list(vals.keys())
    qs = ','.join('?' * len(cols))
    conn.execute(f'INSERT INTO {table} ({",".join(cols)}) VALUES ({qs})',
                 [vals[c] for c in cols])


# ───────────────────────────── verify ─────────────────────────────────────

def verify(conn, cfg):
    """Return a list of problems (empty = healthy). Safe to run any time."""
    problems = []
    offset = cfg['offset']

    owners = conn.execute(
        "SELECT id,name FROM companies WHERE plan='owner'").fetchall()
    if len(owners) != 1:
        problems.append(f'expected exactly 1 owner company, found {len(owners)}')

    # ElektraJobs is identified by name (so this is safe to run before the
    # migration too — it just reports that it is not applied yet).
    el = conn.execute("SELECT id,plan FROM companies WHERE name=? ORDER BY id DESC",
                      (cfg['company_name'],)).fetchone()
    if not el:
        problems.append(f'ElektraJobs company "{cfg["company_name"]}" not found '
                        '(migration not applied yet?)')
        return problems
    if el['plan'] != 'owner':
        problems.append('ElektraJobs company is not the platform owner (plan!=owner)')

    admins = conn.execute("SELECT id,company_id FROM users WHERE role='admin'").fetchall()
    admin_cids = {a['company_id'] for a in admins}
    if admin_cids and admin_cids != {el['id']}:
        problems.append(f"role='admin' users outside ElektraJobs: {admin_cids - {el['id']}}")

    if el:
        ecid = el['id']
        # Every ElektraJobs candidate points at an ElektraJobs mandate.
        bad = conn.execute(
            'SELECT COUNT(*) n FROM candidates c '
            'WHERE c.owner_id=? AND c.mandate_id>0 AND c.mandate_id NOT IN '
            '(SELECT id FROM mandates WHERE owner_id=?)', (ecid, ecid)).fetchone()['n']
        if bad:
            problems.append(f'{bad} ElektraJobs candidates link to a non-ElektraJobs mandate')
        # No invoices / payments cloned into ElektraJobs.
        for t in ('invoices', 'payments', 'expenses'):
            tcol = 'owner_id' if t in ('invoices', 'expenses') else 'company_id'
            n = conn.execute(f'SELECT COUNT(*) n FROM {t} WHERE {tcol}=?', (ecid,)).fetchone()['n']
            if n:
                problems.append(f'{n} rows wrongly cloned into ElektraJobs.{t}')
        # Placement fields cleared.
        n = conn.execute(
            'SELECT COUNT(*) n FROM candidates WHERE owner_id=? AND '
            '(COALESCE(offered_ctc,0)>0 OR COALESCE(placement_fee,0)>0 OR '
            "COALESCE(joining_date,'')!='')", (ecid,)).fetchone()['n']
        if n:
            problems.append(f'{n} ElektraJobs candidates still carry placement/financial data')
    return problems


# ─────────────────────────── orphan cleanup ───────────────────────────────

def _referenced_basenames(conn, queries):
    """Collect basenames referenced by the given (sql) list; missing tables or
    columns are ignored so this is safe across schema versions."""
    names = set()
    for sql in queries:
        try:
            for row in conn.execute(sql).fetchall():
                v = row[0]
                if v:
                    names.add(os.path.basename(str(v)))
        except Exception:
            pass
    return names


def _human(n):
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if n < 1024 or unit == 'TB':
            return f'{n:.1f} {unit}'
        n /= 1024


def cleanup_orphans(conn, *, delete):
    """Delete duplicate files left on disk by earlier (dry-run or failed)
    migration runs. A file is removed ONLY when BOTH are true:
      1. its name matches the migration's fingerprint (bare 32-hex + ext), and
      2. it is referenced by no row in the database.
    Real app files (CVs 'c<id>_<ts>.ext', attachments '<uuid>_<name>') never
    match (1), so they are never touched. Dry-run by default."""
    targets = [
        ('CV files', getattr(server, 'CV_DIR', None),
         _referenced_basenames(conn, [
             'SELECT cv_path FROM candidates',
             'SELECT cv_path FROM submissions'])),
        ('CRM files', getattr(server, 'CRM_FILES_DIR', None),
         _referenced_basenames(conn, [
             'SELECT stored_name FROM crm_attachments'])),
        ('e-mail attachments', getattr(server, 'EMAIL_ATTACH_DIR', None),
         _referenced_basenames(conn, [
             'SELECT path FROM email_attachments'])),
    ]
    grand_n = grand_bytes = 0
    print('\n========== orphan-file cleanup ' +
          ('(DELETING)' if delete else '(PREVIEW — nothing deleted)') +
          ' ==========')
    for label, root, referenced in targets:
        if not root or not os.path.isdir(root):
            print(f'  {label:20} (folder not present, skipped)')
            continue
        n = nbytes = 0
        for dirpath, _dirs, files in os.walk(root):
            for fn in files:
                if not ORPHAN_RE.match(fn):
                    continue               # not a migration duplicate
                if fn in referenced:
                    continue               # safety: still referenced somewhere
                fp = os.path.join(dirpath, fn)
                try:
                    sz = os.path.getsize(fp)
                except OSError:
                    continue
                n += 1
                nbytes += sz
                if delete:
                    try:
                        os.remove(fp)
                    except OSError as e:
                        print(f'    could not delete {fp}: {e}')
        verb = 'deleted' if delete else 'would free'
        print(f'  {label:20} {n:6} orphan file(s), {verb} {_human(nbytes)}')
        grand_n += n
        grand_bytes += nbytes
    print(f'  {"TOTAL":20} {grand_n:6} file(s), {_human(grand_bytes)}')
    if not delete and grand_n:
        print('\n  Re-run with  --delete  to actually remove them.')
    print()
    return grand_n, grand_bytes


# ──────────────────────────── boot-time run ───────────────────────────────

def _env_on(name, default):
    v = os.environ.get(name, default).strip().lower()
    return v in ('1', 'true', 'yes', 'on')


def _prune_old_migration_backups():
    """Delete safety copies left by earlier attempts that never committed.
    Only called when ElektraJobs does not exist yet, i.e. the database is
    still exactly what those copies hold; a fresh copy is taken right after."""
    freed = 0
    try:
        for fn in os.listdir(server.BAK_DIR):
            if fn.startswith('pre_elektra_backup_') and fn.endswith('.db'):
                p = os.path.join(server.BAK_DIR, fn)
                try:
                    freed += os.path.getsize(p)
                    os.remove(p)
                except OSError:
                    pass
    except OSError:
        pass
    if freed:
        print(f'[boot-migrate] removed old migration safety copies ({_human(freed)}).')


def _boot_run(cfg):
    """Non-interactive run used at server boot, before the web app starts, so
    nothing else touches the database. Never raises: returns an exit code."""
    cfg['share_files'] = _env_on('ELEKTRA_SHARE_FILES', '1')
    cfg['lite'] = _env_on('ELEKTRA_LITE', '1')
    conn = _conn()
    if conn.execute('SELECT 1 FROM companies WHERE name=?',
                    (cfg['company_name'],)).fetchone():
        print('[boot-migrate] ElektraJobs already exists — nothing to do. '
              'You can remove ELEKTRA_MIGRATE_ON_BOOT now.')
        return 0
    if not cfg['admin_username'] or len(cfg['admin_password']) < 8:
        print('[boot-migrate] ELEKTRA_ADMIN_USERNAME and ELEKTRA_ADMIN_PASSWORD '
              '(8+ characters) must be set — skipped, nothing changed.')
        return 3
    _prune_old_migration_backups()
    du = shutil.disk_usage(server.DATA_DIR)
    dbsz = os.path.getsize(server.DB_PATH)
    need = int(dbsz * 2.3) + 50 * 1024 * 1024
    print(f'[boot-migrate] disk: {_human(du.free)} free, DB {_human(dbsz)}, '
          f'need about {_human(need)}; share_files={cfg["share_files"]} lite={cfg["lite"]}')
    if du.free < need:
        print('[boot-migrate] not enough free disk — skipped, nothing changed.')
        return 4
    sink = {}
    try:
        rep = run_migration(conn, cfg, commit=True, _report_sink=sink)
    except BaseException as e:  # incl. SystemExit from the guards
        if sink.get('report'):
            _cleanup_copied(sink['report'])
        try:
            conn.execute('ROLLBACK')
        except Exception:
            pass
        print(f'[boot-migrate] FAILED — nothing was changed: {e!r}')
        return 2
    _print_report(rep)
    probs = verify(_conn(), cfg)
    if probs:
        print('[boot-migrate] VERIFY after commit: problems found:')
        for p in probs:
            print('  -', p)
        return 1
    print('[boot-migrate] SUCCESS — VERIFY after commit: all invariants hold ✔')
    return 0


# ─────────────────────────────── main ─────────────────────────────────────

def _print_report(rep):
    print('\n========== ElektraJobs migration ' +
          ('(COMMITTED)' if rep.get('committed') else '(DRY RUN — nothing written)') +
          ' ==========')
    print(f"HireLab  company id : {rep['hirelab_company_id']}  ({rep['hirelab_name']})")
    print(f"ElektraJobs company : {rep['elektra_company_id']}  (plan=owner)")
    print(f"ElektraJobs admin   : {rep['elektra_admin_username']}  (role=admin)")
    if rep.get('backup_path'):
        print(f"Safety backup       : {rep['backup_path']}")
    print(f"ID offset           : {rep['offset']}  (max existing id was {rep['max_existing_id']})")
    print(f"Team members cloned : {rep['users_cloned']}  (usernames suffixed)")
    print(f"HireLab admins demoted to company-admin : {rep.get('hirelab_admins_demoted')}")
    print(f"HireLab settings materialised           : {rep.get('hirelab_settings_materialised')}")
    print(f"CV / attachment files copied            : {rep['files_copied']}")
    if rep.get('files_shared'):
        print(f"CV / attachment files SHARED (not copied): {rep['files_shared']}  "
              "(ElektraJobs points at HireLab's files)")
    print(f"Billing tables excluded                 : {', '.join(rep['skipped_billing'])}")
    rows = sorted(rep['tables'].items(), key=lambda kv: (-kv[1], kv[0]))
    total = sum(rep['tables'].values())
    print(f"\nRows cloned per table (total {total}):")
    for t, n in rows:
        if n:
            print(f'   {t:30} {n}')
    empties = [t for t, n in rep['tables'].items() if n == 0]
    if empties:
        print(f"\n(no HireLab rows in: {', '.join(sorted(empties))})")
    if rep['files_missing']:
        print(f"\n⚠ {len(rep['files_missing'])} files not found on disk (path kept as-is); e.g.:")
        for x in rep['files_missing'][:8]:
            print('   ', x)
    if rep['files_error']:
        print(f"\n⚠ {len(rep['files_error'])} file-copy errors:")
        for x in rep['files_error'][:8]:
            print('   ', x)
    if rep['warnings']:
        print('\n⚠ warnings:')
        for w in rep['warnings']:
            print('   ', w)
    print()


def main():
    ap = argparse.ArgumentParser(description='ElektraJobs take-over migration')
    ap.add_argument('--commit', action='store_true',
                    help='apply the migration (default is a dry run)')
    ap.add_argument('--verify-only', action='store_true',
                    help='only run the health/invariant checks on the DB')
    ap.add_argument('--lite', action='store_true',
                    help='skip big regenerable AI vectors/embeddings (saves disk)')
    ap.add_argument('--share-files', action='store_true',
                    help='do NOT duplicate CV/attachment files; ElektraJobs '
                         'shares HireLab\'s files (saves ~GBs of disk)')
    ap.add_argument('--cleanup-orphans', action='store_true',
                    help='find/remove duplicate files left by earlier runs '
                         '(preview unless --delete is also given)')
    ap.add_argument('--delete', action='store_true',
                    help='with --cleanup-orphans: actually delete the orphans')
    ap.add_argument('--boot', action='store_true',
                    help='non-interactive one-time run before the web server '
                         'starts (used by boot_migrate.py); reads the admin '
                         'login from ELEKTRA_ADMIN_* env vars')
    args = ap.parse_args()
    cfg = load_config()
    if args.lite:
        cfg['lite'] = True
    if getattr(args, 'share_files', False):
        cfg['share_files'] = True
    if args.boot:
        sys.exit(_boot_run(cfg))

    # Quick disk-space heads-up (the clone roughly duplicates the data).
    try:
        import shutil as _sh
        du = _sh.disk_usage(server.DATA_DIR)
        dbsz = os.path.getsize(server.DB_PATH) if os.path.exists(server.DB_PATH) else 0
        free_mb, db_mb = du.free // (1024*1024), dbsz // (1024*1024)
        print(f'[disk] free {free_mb} MB on {server.DATA_DIR}; DB is {db_mb} MB.'
              + ('  [share-files mode: no file duplication]' if cfg.get('share_files') else ''))
        if dbsz and du.free < dbsz * 1.3 and not cfg.get('share_files'):
            print('[disk] WARNING: free space is tight for a full clone. '
                  'Consider --share-files (no file copies) or --lite, grow the '
                  'Render disk, or delete old files in /data/backups.')
    except Exception:
        pass

    # If applying and the admin login was not supplied via env vars, ask for it
    # interactively — so nothing long needs to be pasted into the shell.
    if args.commit and not args.verify_only:
        if not cfg['admin_username']:
            cfg['admin_username'] = input(
                'ElektraJobs super-admin username banao (e.g. elektra_admin): ').strip().lower()
        if len(cfg['admin_password']) < 8:
            import getpass
            while True:
                pw = getpass.getpass('Password banao (min 8 chars, type karo — screen pe nahi dikhega): ')
                pw2 = getpass.getpass('Password dubara: ')
                if pw != pw2:
                    print('  dono password alag hain, phir se.')
                elif len(pw) < 8:
                    print('  kam se kam 8 characters chahiye.')
                else:
                    cfg['admin_password'] = pw
                    break
        if not cfg['admin_email']:
            cfg['admin_email'] = input('Admin email (optional, seedha Enter dabao skip ke liye): ').strip().lower()

    conn = _conn()
    if getattr(args, 'cleanup_orphans', False):
        cleanup_orphans(conn, delete=args.delete)
        return
    if args.verify_only:
        probs = verify(conn, cfg)
        if probs:
            print('VERIFY: problems found:')
            for p in probs:
                print('  -', p)
            sys.exit(1)
        print('VERIFY: all invariants hold ✔')
        return

    import sqlite3 as _sq
    _sink = {}
    try:
        rep = run_migration(conn, cfg, commit=args.commit, _report_sink=_sink)
    except _sq.OperationalError as e:
        if _sink.get('report'):
            _cleanup_copied(_sink['report'])
        try:
            conn.execute('ROLLBACK')
        except Exception:
            pass
        if 'full' in str(e).lower():
            print('\n*** DISK FULL — nothing was changed (safe). ***')
            print('The clone needs room for a copy of the data. Options:')
            print('  1. First free the ~GBs already leaked by earlier runs:')
            print('       python3 migrate_elektrajobs.py --cleanup-orphans          (preview)')
            print('       python3 migrate_elektrajobs.py --cleanup-orphans --delete (apply)')
            print('  2. Re-run with  --lite  (skips big AI vectors/embeddings,')
            print('     which ElektraJobs rebuilds on its own).')
            print('  3. Grow the Render disk (Settings -> Disk -> larger size).')
            print('  4. Free space: delete old files in /data/backups.')
            sys.exit(2)
        raise
    except Exception:
        if _sink.get('report'):
            _cleanup_copied(_sink['report'])
        try:
            conn.execute('ROLLBACK')
        except Exception:
            pass
        raise
    _print_report(rep)
    if args.commit:
        probs = verify(_conn(), cfg)
        if probs:
            print('VERIFY after commit: problems found:')
            for p in probs:
                print('  -', p)
            sys.exit(1)
        print('VERIFY after commit: all invariants hold ✔')
    else:
        print('This was a DRY RUN. Re-run with --commit (and the ELEKTRA_ADMIN_* '
              'env vars) to apply. Back up the DB first.')


if __name__ == '__main__':
    main()
