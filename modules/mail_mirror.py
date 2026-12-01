"""
Email Box — Gmail -> ATS state mirror for the WHOLE mailbox (Dec 2026, Wave 1 PR A)

The Sync check on the company mailbox showed why the ATS said 421 unread when
Gmail said 2:
  * 381 had been read in Gmail, but the sync only refreshed "read" for the last
    30 days, so older mail stayed unread in the ATS forever
  * 35 had been deleted in Gmail (and Gmail's Trash emptied after 30 days)
  * 2 had been archived in Gmail; the ATS only mirrored deletes
It also showed 16 starred mails in Gmail and none in the ATS, and 106 ATS
threads that mixed several Gmail conversations (the ATS grouped by sender +
subject, so every "Interview Schedule" from one client became one thread).

What this pass does, for every mail of the mailbox, however old:
  read / unread      Gmail's \\Seen
  star               Gmail's \\Flagged
  archived           an Inbox mail that no longer carries Gmail's \\Inbox label
  deleted            a mail that is no longer in Gmail at all (or is in Gmail's
                     Trash / Spam) -> the ATS Trash, so it can still be restored
                     and its candidate link is kept
  thread             Gmail's own conversation id (X-GM-THRID)

ONE-WAY and change-based. The last Gmail state seen is kept per mail
(gm_seen / gm_flagged / gm_inbox). The ATS copy is only changed when GMAIL
changed since then, so a mail you starred or archived inside the ATS is never
undone just because Gmail does not know about it yet (two-way comes in PR C).
The first pass applies only what is safe: read, starred, archived, deleted;
it never makes a mail unread or un-archives it.

Nothing is written to Gmail: folders are opened read-only, FLAGS / labels /
Message-ID headers are read with FETCH (headers with BODY.PEEK).

Runs from the normal sync (server._sync_mailbox_impl) at most every
`mail_mirror_minutes` (default 10). A full pass on a ~6,000-mail mailbox reads
about 1 MB the first time (Message-IDs) and ~600 KB after that.

Safety
  * a mail is only called deleted after a COMPLETE list of All Mail was read
  * if one pass would delete more than max(50, 20% of the mapped mail), it
    deletes nothing and records why (shown by the Sync check)
  * Drafts are never touched; a Sent mail is only deleted if it was seen in
    Gmail before (mail sent from the ATS through another server stays)
  * mail newer than 30 minutes is left alone (Gmail may not list it yet)
"""

import re
import json
import time
import base64

from modules.shared import ts
from modules import register_migration

FULL_EVERY_MIN = 10
FETCH_BATCH = 1000
TRASH_SCAN = 5000
GUARD_MIN, GUARD_SHARE = 50, 0.20
FRESH_SEC = 30 * 60

_COLS = (('gm_uid', 'INTEGER'), ('gm_thrid', 'TEXT'), ('gm_seen', 'INTEGER'), ('gm_flagged', 'INTEGER'),
         ('gm_inbox', 'INTEGER'), ('gm_labels', 'TEXT'), ('gm_at', 'TEXT'),
         ('gm_cat', 'TEXT'),           # Gmail's category: primary / updates / promotions / social / forums
         ('backfilled', 'INTEGER'))    # 1 = came in with the history download (old mail)


@register_migration
def _migrate(conn):
    for col, typ in _COLS:
        try:
            conn.execute('ALTER TABLE emails ADD COLUMN %s %s' % (col, typ))
        except Exception:
            pass
    try:
        conn.execute('CREATE INDEX IF NOT EXISTS idx_emails_gm_uid ON emails(owner_id, user_id, gm_uid)')
    except Exception:
        pass
    conn.execute('''CREATE TABLE IF NOT EXISTS mail_mirror_state (
        company_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL DEFAULT 0,
        uidvalidity TEXT DEFAULT '',
        last_full_at REAL DEFAULT 0,
        last_summary TEXT DEFAULT '',
        PRIMARY KEY (company_id, user_id))''')
    # history download: All Mail UIDs the ATS does not have yet (refilled by every full pass)
    conn.execute('''CREATE TABLE IF NOT EXISTS mail_backfill_queue (
        company_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL DEFAULT 0,
        gm_uid INTEGER NOT NULL,
        tries INTEGER DEFAULT 0,
        PRIMARY KEY (company_id, user_id, gm_uid))''')
    conn.commit()


# ══════════════════════════════════════════════════════════════════════════
#  IMAP helpers
# ══════════════════════════════════════════════════════════════════════════
def mutf7_decode(s):
    """IMAP modified UTF-7 (RFC 3501 5.1.3): '&JxT+Dw-' -> '✅', 'A &- B' -> 'A & B'."""
    s = str(s or '')
    if '&' not in s:
        return s

    def dec(m):
        body = m.group(1)
        if body == '':
            return '&'
        b = body.replace(',', '/')
        b += '=' * (-len(b) % 4)
        try:
            return base64.b64decode(b).decode('utf-16-be')
        except Exception:
            return m.group(0)
    return re.sub(r'&([A-Za-z0-9+,]*)-', dec, s)


def _s(b):
    return b.decode('utf-8', 'replace') if isinstance(b, (bytes, bytearray)) else str(b or '')


def is_gmail(M):
    caps = getattr(M, 'capabilities', ()) or ()
    return any(_s(c).upper() == 'X-GM-EXT-1' for c in caps)


_UID = re.compile(rb'\bUID (\d+)')
_THR = re.compile(rb'X-GM-THRID (\d+)')
_FLAGS = re.compile(rb'FLAGS \(([^)]*)\)')
_LABELS = re.compile(rb'X-GM-LABELS \(((?:[^()"]|"(?:[^"\\]|\\.)*")*)\)')


def _unquote(tok):
    if len(tok) >= 2 and tok[0] == '"' and tok[-1] == '"':
        return re.sub(r'\\(.)', r'\1', tok[1:-1])
    return tok


def parse_state(data):
    """{uid: {'seen','flagged','labels','thrid'}} from UID FETCH (UID FLAGS X-GM-LABELS X-GM-THRID)."""
    out = {}
    for part in data or []:
        meta = part[0] if isinstance(part, tuple) else part
        if not isinstance(meta, (bytes, bytearray)):
            continue
        u = _UID.search(meta)
        if not u:
            continue
        f, l, t = _FLAGS.search(meta), _LABELS.search(meta), _THR.search(meta)
        flags = f.group(1).lower() if f else b''
        labels = []
        if l:
            labels = [mutf7_decode(_unquote(x)) for x in re.findall(r'"(?:[^"\\]|\\.)*"|\S+', _s(l.group(1)))]
        out[int(u.group(1))] = {'seen': b'\\seen' in flags, 'flagged': b'\\flagged' in flags,
                                'labels': labels, 'thrid': _s(t.group(1)) if t else ''}
    return out


def parse_mids(data):
    """{uid: message-id} from UID FETCH (UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])."""
    import email as emaillib
    out = {}
    for part in data or []:
        if not isinstance(part, tuple) or len(part) < 2:
            continue
        u = _UID.search(part[0] or b'')
        if not u:
            continue
        mid = (emaillib.message_from_bytes(part[1] or b'').get('Message-ID') or '').strip()
        if mid:
            out[int(u.group(1))] = mid
    return out


def _q(name):
    return '"' + name.replace('\\', '\\\\').replace('"', '\\"') + '"'


def _uids(M):
    typ, data = M.uid('SEARCH', None, 'ALL')
    if typ != 'OK':
        raise RuntimeError('UID SEARCH failed')
    return [int(x) for x in (data[0] or b'').split()] if data else []


def _fetch(M, uids, what, parse):
    out = {}
    for i in range(0, len(uids), FETCH_BATCH):
        chunk = ','.join(str(u) for u in uids[i:i + FETCH_BATCH])
        typ, data = M.uid('FETCH', chunk, what)
        if typ != 'OK':
            raise RuntimeError('UID FETCH failed')
        out.update(parse(data))
    return out


def _folders(M):
    from modules.mail_diag import list_folders
    special, _labels = list_folders(M)
    return special


def _gone_mids(M, special):
    """Message-IDs (lower-case) in Gmail's Trash and Spam (newest TRASH_SCAN each)."""
    out = set()
    for k in ('trash', 'spam'):
        if k not in special:
            continue
        typ, _ = M.select(_q(special[k]), readonly=True)
        if typ != 'OK':
            continue
        u = _uids(M)[-TRASH_SCAN:]
        out |= {m.lower() for m in _fetch(M, u, '(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])', parse_mids).values()}
    return out


# ══════════════════════════════════════════════════════════════════════════
#  The pass
# ══════════════════════════════════════════════════════════════════════════
def _state(conn, oid, uid):
    r = conn.execute('SELECT * FROM mail_mirror_state WHERE company_id=? AND user_id=?', (oid, uid)).fetchone()
    return dict(r) if r else {'uidvalidity': '', 'last_full_at': 0, 'last_summary': ''}


def _save_state(conn, oid, uid, uidvalidity, summary):
    conn.execute('''INSERT INTO mail_mirror_state (company_id, user_id, uidvalidity, last_full_at, last_summary)
                    VALUES (?,?,?,?,?) ON CONFLICT(company_id, user_id) DO UPDATE SET uidvalidity=excluded.uidvalidity,
                    last_full_at=excluded.last_full_at, last_summary=excluded.last_summary''',
                 (oid, uid, uidvalidity, time.time(), json.dumps(summary)))
    conn.commit()


def due(conn, oid, uid, minutes=None):
    try:
        from modules.shared import _core
        minutes = minutes or int(_core().get_setting('mail_mirror_minutes', str(FULL_EVERY_MIN)) or FULL_EVERY_MIN)
    except Exception:
        minutes = minutes or FULL_EVERY_MIN
    try:
        last = float(_state(conn, oid, uid).get('last_full_at') or 0)
    except Exception:
        last = 0
    return time.time() - last >= max(1, minutes) * 60


def mirror(M, conn, oid, uid, now=None):
    """One full Gmail -> ATS state pass for mailbox (oid, uid). Returns a summary dict.
    Call inside the mailbox's sync (its IMAP connection M is logged in)."""
    now = now or time.time()
    oid, uid = int(oid or 0), int(uid or 0)
    if not is_gmail(M):
        return {'skipped': 'not a Gmail mailbox'}
    special = _folders(M)
    if 'all' not in special:
        return {'skipped': 'Gmail "All Mail" folder not visible over IMAP (enable it in Gmail IMAP settings)'}
    typ, _ = M.select(_q(special['all']), readonly=True)
    if typ != 'OK':
        return {'skipped': 'could not open All Mail'}
    try:
        uv = _s((M.response('UIDVALIDITY')[1] or [b''])[0])
    except Exception:
        uv = ''
    st = _state(conn, oid, uid)
    box = 'owner_id=? AND COALESCE(user_id,0)=?'
    if st.get('uidvalidity') and uv and st['uidvalidity'] != uv:
        conn.execute('UPDATE emails SET gm_uid=NULL WHERE ' + box, (oid, uid))   # Gmail renumbered: map again

    all_uids = _uids(M)
    state = _fetch(M, all_uids, '(UID FLAGS X-GM-LABELS X-GM-THRID)', parse_state)
    rows = [dict(r) for r in conn.execute(
        'SELECT id, msg_id, folder, is_read, is_starred, is_archived, is_deleted, thread_id, in_reply_to, date_ts, '
        'created_at, gm_uid, gm_uid AS gm_uid0, gm_thrid, gm_seen, gm_flagged, gm_inbox, gm_labels, gm_cat '
        'FROM emails WHERE ' + box, (oid, uid))]
    cats = _categories(M)
    present = set(all_uids)

    # map ATS mails to Gmail UIDs by Message-ID (only the UIDs not mapped yet)
    by_mid = {}
    for r in rows:
        mid = (r['msg_id'] or '').strip().lower()
        if mid.startswith('<') or '@' in mid:
            by_mid.setdefault(mid, []).append(r)
    known = {r['gm_uid'] for r in rows if r['gm_uid']}
    need = [u for u in all_uids if u not in known]
    unmapped = any(r['gm_uid'] is None or r['gm_uid'] not in present for r in rows if (r['msg_id'] or '').startswith('<'))
    if need and unmapped:
        mids = _fetch(M, need, '(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])', parse_mids)
        for u, mid in mids.items():
            for r in by_mid.get(mid.lower(), []):
                r['gm_uid'] = u

    s = {'gmail_messages': len(all_uids), 'mapped': 0, 'read': 0, 'unread': 0, 'starred': 0, 'unstarred': 0,
         'archived': 0, 'unarchived': 0, 'deleted': 0, 'rethreaded': 0, 'delete_guard': 0}
    upd, newtid, gone = [], {}, []
    for r in rows:
        g = state.get(r['gm_uid']) if r['gm_uid'] else None
        if g is None:
            gone.append(r)
            continue
        s['mapped'] += 1
        ginbox = '\\Inbox' in g['labels']
        f = {}
        first = r['gm_seen'] is None
        if r['folder'] != 'Drafts':
            if first:
                if g['seen'] and not r['is_read']:
                    f['is_read'] = 1
            elif int(r['gm_seen']) != int(g['seen']) and int(r['is_read'] or 0) != int(g['seen']):
                f['is_read'] = int(g['seen'])
        if r['gm_flagged'] is None:
            if g['flagged'] and not r['is_starred']:
                f['is_starred'] = 1
        elif int(r['gm_flagged']) != int(g['flagged']) and int(r['is_starred'] or 0) != int(g['flagged']):
            f['is_starred'] = int(g['flagged'])
        if r['folder'] == 'Inbox' and not r['is_deleted']:
            if r['gm_inbox'] is None:
                if not ginbox and not r['is_archived']:
                    f['is_archived'] = 1
            elif int(r['gm_inbox']) != int(ginbox) and int(r['is_archived'] or 0) != int(not ginbox):
                f['is_archived'] = int(not ginbox)
        if g['thrid']:
            tid = 'gm-' + g['thrid']
            if r['thread_id'] != tid:
                newtid[r['id']] = (r['thread_id'], tid)
                f['thread_id'] = tid
        for k, name in (('is_read', ('read', 'unread')), ('is_starred', ('starred', 'unstarred')),
                        ('is_archived', ('archived', 'unarchived'))):
            if k in f:
                s[name[0] if f[k] else name[1]] += 1
        gm = {'gm_uid': r['gm_uid'], 'gm_thrid': g['thrid'], 'gm_seen': int(g['seen']),
              'gm_flagged': int(g['flagged']), 'gm_inbox': int(ginbox),
              'gm_labels': json.dumps([x for x in g['labels'] if not x.startswith('\\')]),
              'gm_cat': cats.get(r['gm_uid'], 'primary') if cats is not None else r['gm_cat']}
        same = all((r['gm_uid0'] if k == 'gm_uid' else r.get(k)) == v for k, v in gm.items())
        if f or not same:                             # untouched mails are not rewritten (keeps the DB lock short)
            f.update(gm)
            f['gm_at'] = ts()
            upd.append((r['id'], f))

    # deleted in Gmail: gone from All Mail (complete list read above)
    trash = None
    dele = []
    for r in gone:
        if r['is_deleted'] or r['folder'] == 'Drafts':
            continue
        mid = (r['msg_id'] or '').strip()
        if not mid.startswith('<'):
            continue                                  # no real Message-ID: cannot tell
        if r['folder'] == 'Sent' and r['gm_seen'] is None:
            continue                                  # never seen in Gmail (may have left through another server)
        if r['folder'] not in ('Inbox', 'Sent'):
            continue
        if now - float(r['date_ts'] or now) < FRESH_SEC:
            continue
        dele.append(r)
    limit = max(GUARD_MIN, int(GUARD_SHARE * max(1, s['mapped'])))
    if len(dele) > limit:
        s['delete_guard'] = len(dele)
        dele = []
    elif dele:
        trash = _gone_mids(M, special)
    for r in dele:
        upd.append((r['id'], {'is_deleted': 1, 'gm_uid': None, 'gm_at': ts()}))
        s['deleted'] += 1
    s['deleted_in_trash_or_spam'] = sum(1 for r in dele if trash and (r['msg_id'] or '').strip().lower() in trash)

    for eid, f in upd:
        cols = ', '.join('%s=?' % k for k in f)
        conn.execute('UPDATE emails SET ' + cols + ' WHERE id=?', list(f.values()) + [eid])
    s['rethreaded'] = len(newtid)
    _follow_threads(conn, oid, uid, rows, newtid)
    # history download: every All Mail UID the ATS does not have (drafts excluded)
    mapped = {r['gm_uid'] for r in rows if r['gm_uid']}
    missing = [u for u in all_uids if u not in mapped and '\\Draft' not in state.get(u, {}).get('labels', [])]
    conn.execute('DELETE FROM mail_backfill_queue WHERE company_id=? AND user_id=?', (oid, uid))
    conn.executemany('INSERT INTO mail_backfill_queue (company_id, user_id, gm_uid) VALUES (?,?,?)',
                     [(oid, uid, u) for u in missing])
    s['backfill_left'] = len(missing)
    s['categories'] = cats is not None
    conn.commit()
    _save_state(conn, oid, uid, uv, s)
    return s


CATS = ('promotions', 'updates', 'social', 'forums')


def _categories(M):
    """{uid: category} for the selected All Mail, from Gmail's own category search
    (X-GM-RAW "category:..."); mail in none of them is Primary. None if Gmail refuses."""
    out = {}
    try:
        for c in CATS:
            typ, data = M.uid('SEARCH', 'X-GM-RAW', '"category:%s"' % c)
            if typ != 'OK':
                return None
            for u in (data[0] or b'').split() if data else []:
                out.setdefault(int(u), c)
    except Exception:
        return None
    return out


def _follow_threads(conn, oid, uid, rows, newtid):
    """Mails without a Gmail match (ATS drafts, mail sent elsewhere) follow their
    conversation; campaign replies keep matching their campaign."""
    if not newtid:
        return
    by_mid = {(r['msg_id'] or '').strip().lower(): newtid[r['id']][1] for r in rows if r['id'] in newtid}
    old_to_new = {}
    for _eid, (old, new) in newtid.items():
        if old:
            old_to_new.setdefault(old, set()).add(new)
    for r in rows:
        if r['id'] in newtid or r['gm_uid']:
            continue
        old = r['thread_id']
        tgt = by_mid.get((r['in_reply_to'] or '').strip().lower())
        if not tgt and old in old_to_new and len(old_to_new[old]) == 1:
            tgt = next(iter(old_to_new[old]))
        if tgt and tgt != old:
            conn.execute('UPDATE emails SET thread_id=? WHERE id=?', (tgt, r['id']))
    try:
        for old, news in old_to_new.items():
            if len(news) == 1:
                conn.execute('UPDATE campaign_recipients SET thread_id=? WHERE owner_id=? AND thread_id=?',
                             (next(iter(news)), oid, old))
    except Exception:
        pass                                          # no campaigns table yet


def run_if_due(M, conn, oid, uid):
    """Called from the sync. Never raises: a failed mirror must not stop mail arriving."""
    try:
        if not due(conn, oid, uid):
            return None
        s = mirror(M, conn, oid, uid)
        print('[mail-mirror] %s/%s %s' % (oid, uid, s))
        return s
    except Exception as e:
        print('[mail-mirror] %s/%s failed: %s: %s' % (oid, uid, type(e).__name__, e))
        try:
            conn.rollback()
        except Exception:
            pass
        return None


def last_summary(conn, oid, uid):
    try:
        st = _state(conn, oid, uid)
        return {'at': st.get('last_full_at') or 0, 'summary': json.loads(st.get('last_summary') or '{}')}
    except Exception:
        return {}


# ══════════════════════════════════════════════════════════════════════════
#  History download (Wave 1 PR B)
# ══════════════════════════════════════════════════════════════════════════
# The normal sync only reads the last 30 days (90 on the first run) and at most
# 1,500 mails per folder; the Sync check found 1,407 of 2,309 Gmail Inbox mails
# (and ~2,900 of 5,801 overall) missing. The full pass above queues every All Mail
# UID the ATS does not have; each sync then downloads the next few, newest first.
#
# Memory: one mail at a time; a mail above BACKFILL_MAX_BYTES is stored with its
# headers only (a note says to open it in Gmail), and one pass stops after
# BACKFILL_PASS_BYTES. Spam and Trash are not in All Mail, so they never come in.
BACKFILL_BATCH = 100
BACKFILL_MAX_BYTES = 10 * 1024 * 1024
BACKFILL_PASS_BYTES = 25 * 1024 * 1024
BACKFILL_TRIES = 3
TOO_BIG_NOTE = ('This mail is larger than 10 MB, so only its details were downloaded to the ATS. '
                'Open it in Gmail to read it.')

_SIZE = re.compile(rb'RFC822\.SIZE (\d+)')


def queue_left(conn, oid, uid):
    try:
        return conn.execute('SELECT COUNT(*) FROM mail_backfill_queue WHERE company_id=? AND user_id=?',
                            (oid, uid)).fetchone()[0]
    except Exception:
        return 0


def _batch():
    try:
        from modules.shared import _core
        return max(1, min(int(_core().get_setting('mail_backfill_batch', str(BACKFILL_BATCH)) or BACKFILL_BATCH), 500))
    except Exception:
        return BACKFILL_BATCH


def backfill(M, conn, oid, uid, user, batch=None):
    """Download the next queued old mails (newest first). Returns a summary dict."""
    import email as emaillib
    from modules.shared import _core
    core = _core()
    oid, uid = int(oid or 0), int(uid or 0)
    batch = batch or _batch()
    todo = [r[0] for r in conn.execute(
        'SELECT gm_uid FROM mail_backfill_queue WHERE company_id=? AND user_id=? ORDER BY gm_uid DESC LIMIT ?',
        (oid, uid, batch))]
    s = {'downloaded': 0, 'headers_only': 0, 'already_here': 0, 'gone': 0, 'failed': 0}
    if not todo or not is_gmail(M):
        return s
    special = _folders(M)
    if 'all' not in special or M.select(_q(special['all']), readonly=True)[0] != 'OK':
        return s
    sizes = {}
    typ, data = M.uid('FETCH', ','.join(str(u) for u in todo), '(UID RFC822.SIZE)')
    for part in (data or []) if typ == 'OK' else []:
        meta = part[0] if isinstance(part, tuple) else part
        if isinstance(meta, (bytes, bytearray)):
            u, z = _UID.search(meta), _SIZE.search(meta)
            if u:
                sizes[int(u.group(1))] = int(z.group(1)) if z else 0
    email_to_cid = {}
    for r in conn.execute("SELECT id, email FROM candidates WHERE owner_id=? AND COALESCE(email,'')!=''", (oid,)):
        email_to_cid[(r['email'] or '').strip().lower()] = r['id']
    used = 0
    for u in todo:
        if used >= BACKFILL_PASS_BYTES:
            break
        if u not in sizes:                            # no longer in All Mail
            conn.execute('DELETE FROM mail_backfill_queue WHERE company_id=? AND user_id=? AND gm_uid=?', (oid, uid, u))
            s['gone'] += 1
            continue
        big = sizes[u] > BACKFILL_MAX_BYTES
        part_name = 'BODY.PEEK[HEADER]' if big else 'BODY.PEEK[]'
        try:
            typ, data = M.uid('FETCH', str(u), '(UID FLAGS X-GM-LABELS X-GM-THRID %s)' % part_name)
            item = next((p for p in (data or []) if isinstance(p, tuple)), None)
            if typ != 'OK' or item is None:
                raise RuntimeError('empty fetch')
            g = parse_state([item[0]]).get(u) or {'seen': False, 'flagged': False, 'labels': [], 'thrid': ''}
            raw = item[1] or b''
            used += len(raw)
            msg = emaillib.message_from_bytes(raw)
            labels = g['labels']
            folder = 'Sent' if ('\\Sent' in labels and '\\Inbox' not in labels) else 'Inbox'
            eid, inserted = core._ingest_mail(conn, oid, uid, user, msg, folder, email_to_cid, g['thrid'],
                                              fallback_mid='gm:%d' % u, backfill=True)
            f = {'gm_uid': u, 'gm_thrid': g['thrid'], 'gm_seen': int(g['seen']), 'gm_flagged': int(g['flagged']),
                 'gm_inbox': int('\\Inbox' in labels), 'gm_at': ts(),
                 'gm_labels': json.dumps([x for x in labels if not x.startswith('\\')])}
            if inserted:
                f.update({'is_read': 1 if folder == 'Sent' else int(g['seen']), 'is_starred': int(g['flagged']),
                          'is_archived': int(folder == 'Inbox' and '\\Inbox' not in labels)})
                if big:
                    f.update({'body': TOO_BIG_NOTE, 'snippet': TOO_BIG_NOTE[:200]})
                    s['headers_only'] += 1
                s['downloaded'] += 1
            else:
                s['already_here'] += 1
            cols = ', '.join('%s=?' % k for k in f)
            conn.execute('UPDATE emails SET ' + cols + ' WHERE id=?', list(f.values()) + [eid])
            conn.execute('DELETE FROM mail_backfill_queue WHERE company_id=? AND user_id=? AND gm_uid=?', (oid, uid, u))
            conn.commit()                             # one mail at a time: the DB lock is never held over the network
        except Exception as e:
            s['failed'] += 1
            print('[mail-backfill] %s/%s uid %s: %s: %s' % (oid, uid, u, type(e).__name__, e))
            try:
                conn.rollback()
                conn.execute('UPDATE mail_backfill_queue SET tries=tries+1 WHERE company_id=? AND user_id=? AND gm_uid=?',
                             (oid, uid, u))
                conn.execute('DELETE FROM mail_backfill_queue WHERE company_id=? AND user_id=? AND gm_uid=? AND tries>=?',
                             (oid, uid, u, BACKFILL_TRIES))
                conn.commit()
            except Exception:
                pass
    s['left'] = queue_left(conn, oid, uid)
    return s


def run_backfill(M, conn, oid, uid, user):
    """Called from every sync pass after the mirror. Never raises."""
    try:
        if not queue_left(conn, oid, uid):
            return None
        s = backfill(M, conn, oid, uid, user)
        if s.get('downloaded') or s.get('failed'):
            print('[mail-backfill] %s/%s %s' % (oid, uid, s))
        return s
    except Exception as e:
        print('[mail-backfill] %s/%s failed: %s: %s' % (oid, uid, type(e).__name__, e))
        try:
            conn.rollback()
        except Exception:
            pass
        return None
