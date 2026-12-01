"""
Email Box — Sync diagnosis (Dec 2026, READ-ONLY)

Step one of Wave 1 of the Gmail gap report. Before the sync is rebuilt
(two-way, whole history, Gmail labels), this report says on the company's real
mailbox WHY the ATS and Gmail differ, e.g. why the ATS showed 420 unread when
Gmail showed 1. Nothing is changed anywhere:

  * Gmail: every folder is opened read-only (EXAMINE) and only headers are
    fetched with BODY.PEEK, so no mail is marked read, moved or flagged.
  * ATS: SELECT only.

  GET /api/emailbox/sync-diagnosis?box=me     your own mailbox
  GET /api/emailbox/sync-diagnosis            the company mailbox (admins only)

What it compares
  1. Every mail the ATS counts as UNREAD in its Inbox, looked up in Gmail by
     Message-ID and put in one bucket:
       unread_in_gmail      still unread in Gmail's Inbox (the ATS is right)
       read_in_gmail        in Gmail's Inbox but read there (ATS not updated;
                            split into inside / outside the 30-day window the
                            sync refreshes)
       archived_in_gmail    no longer in Gmail's Inbox (archived or filtered
                            away), split into read / unread there
       trash_or_spam        in Gmail's Trash or Spam
       not_found            not in the Gmail folders scanned (deleted, or older
                            than the scan reached)
       no_message_id        the ATS has no Message-ID to look it up with
  2. Messages vs conversations: Gmail's unread number counts conversations,
     the ATS chip counts messages.
  3. Coverage: Gmail folder sizes (Inbox, All Mail, Sent, Drafts, Starred,
     labels) against what the ATS holds, and the oldest mail in each.
  4. Threads: for mails found on both sides, Gmail conversations the ATS splits
     into several threads, and ATS threads that mix several Gmail conversations.
  5. The mailbox's sync status (last success, last error).

Scan limits keep one run to roughly a minute on a big mailbox (see SCAN_*);
the report says when a limit was hit.
"""

import re
import time
import datetime

from flask import Blueprint, request, jsonify, session

from modules.shared import get_db, effective_company_id, is_company_admin, login_required, _core

bp = Blueprint('mail_diag', __name__, url_prefix='/api/emailbox')

SCAN_INBOX = 10000        # newest Gmail Inbox messages read (headers only)
SCAN_ALL = 20000          # newest All Mail messages since the oldest ATS unread
SCAN_TRASH = 5000         # newest Trash / Spam messages
ATS_UNREAD_MAX = 5000     # ATS unread mails checked one by one
FETCH_BATCH = 500
REFRESH_DAYS = 30         # the window the current sync refreshes "read" for
SAMPLE = 8                # example mails shown per bucket

SPECIAL = {'\\All': 'all', '\\Sent': 'sent', '\\Drafts': 'drafts', '\\Flagged': 'starred',
           '\\Important': 'important', '\\Trash': 'trash', '\\Junk': 'spam'}


# ══════════════════════════════════════════════════════════════════════════
#  IMAP helpers (read-only)
# ══════════════════════════════════════════════════════════════════════════
def _s(b):
    return b.decode('utf-8', 'replace') if isinstance(b, (bytes, bytearray)) else str(b or '')


def norm_mid(m):
    m = (m or '').strip()
    return m.lower()


def list_folders(M):
    """{'inbox': 'INBOX', 'all': '[Gmail]/All Mail', ...} and the user labels [name, ...]."""
    special, labels = {'inbox': 'INBOX'}, []
    typ, data = M.list()
    if typ != 'OK':
        return special, labels
    for line in data or []:
        s = _s(line)
        m = re.match(r'\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$', s)
        if not m:
            continue
        name = m.group('name').strip()
        if name.startswith('"') and name.endswith('"'):
            name = name[1:-1].replace('\\"', '"')
        flags = m.group('flags')
        if '\\Noselect' in flags:
            continue
        hit = next((v for k, v in SPECIAL.items() if k in flags), None)
        if hit:
            special[hit] = name
        elif name.upper() != 'INBOX' and not name.startswith('[Gmail]') and not name.startswith('[Google Mail]'):
            labels.append(name)
    return special, labels


def _q(name):
    return '"' + name.replace('\\', '\\\\').replace('"', '\\"') + '"'


def status(M, name):
    """{'messages': n, 'unseen': n} or None."""
    try:
        typ, data = M.status(_q(name), '(MESSAGES UNSEEN)')
    except Exception:
        return None
    if typ != 'OK' or not data:
        return None
    s = _s(data[0])
    mm, mu = re.search(r'MESSAGES (\d+)', s), re.search(r'UNSEEN (\d+)', s)
    return {'messages': int(mm.group(1)) if mm else 0, 'unseen': int(mu.group(1)) if mu else 0}


_META = re.compile(rb'X-GM-THRID (\d+)')
_FLAGS = re.compile(rb'FLAGS \(([^)]*)\)')
_LABELS = re.compile(rb'X-GM-LABELS \(((?:[^()"]|"(?:[^"\\]|\\.)*")*)\)')


def unquote(tok):
    """An IMAP atom or quoted string: '"\\\\Inbox"' -> '\\Inbox', 'Newsletter' -> 'Newsletter'."""
    if len(tok) >= 2 and tok[0] == '"' and tok[-1] == '"':
        return re.sub(r'\\(.)', r'\1', tok[1:-1])
    return tok


def parse_fetch(data):
    """[{'mid','thrid','seen','labels'}] from a FETCH of
    (X-GM-THRID FLAGS [X-GM-LABELS] BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])."""
    import email as emaillib
    out = []
    for part in data or []:
        if not isinstance(part, tuple) or len(part) < 2:
            continue
        meta, hdr = part[0] or b'', part[1] or b''
        t, f, l = _META.search(meta), _FLAGS.search(meta), _LABELS.search(meta)
        mid = (emaillib.message_from_bytes(hdr).get('Message-ID') or '').strip()
        labels = []
        if l:
            labels = [unquote(x) for x in re.findall(r'"(?:[^"\\]|\\.)*"|\S+', _s(l.group(1)))]
        out.append({'mid': mid, 'thrid': _s(t.group(1)) if t else '',
                    'seen': bool(f and b'\\seen' in f.group(1).lower()),
                    'labels': labels})
    return out


def scan(M, name, limit, since=None, labels=False):
    """Headers of the newest `limit` messages of a folder (read-only).
    Returns (rows, total_in_folder, truncated)."""
    typ, _ = M.select(_q(name), readonly=True)
    if typ != 'OK':
        return [], 0, False
    crit = '(SINCE %s)' % since.strftime('%d-%b-%Y') if since else 'ALL'
    typ, data = M.uid('SEARCH', None, crit)
    if typ != 'OK' or not data or not data[0]:
        return [], 0, False
    uids = data[0].split()
    total = len(uids)
    uids = uids[-limit:]
    what = '(X-GM-THRID FLAGS%s BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])' % (' X-GM-LABELS' if labels else '')
    rows = []
    for i in range(0, len(uids), FETCH_BATCH):
        chunk = b','.join(uids[i:i + FETCH_BATCH]).decode()
        typ, d = M.uid('FETCH', chunk, what)
        if typ == 'OK':
            rows.extend(parse_fetch(d))
    return rows, total, total > len(uids)


# ══════════════════════════════════════════════════════════════════════════
#  The comparison (pure: takes the scans, returns the report)
# ══════════════════════════════════════════════════════════════════════════
def _day(ts_):
    try:
        return datetime.datetime.fromtimestamp(float(ts_)).strftime('%Y-%m-%d') if ts_ else ''
    except Exception:
        return ''


def classify(unread, inbox_rows, all_rows, gone_rows, now=None):
    """Put every ATS-unread mail in one bucket. unread: [{'id','msg_id','date_ts','subject','from','thread_id'}]."""
    now = now or time.time()
    inbox = {norm_mid(r['mid']): r for r in inbox_rows if r['mid']}
    allm = {norm_mid(r['mid']): r for r in all_rows if r['mid']}
    gone = {norm_mid(r['mid']) for r in gone_rows if r['mid']}
    keys = ('unread_in_gmail', 'read_in_gmail_recent', 'read_in_gmail_old', 'archived_in_gmail_read',
            'archived_in_gmail_unread', 'trash_or_spam', 'not_found', 'no_message_id')
    buckets = {k: [] for k in keys}
    for e in unread:
        mid = (e.get('msg_id') or '').strip()
        k = norm_mid(mid)
        if not mid or not mid.startswith('<') and re.match(r'^(Inbox|Sent):\d+$', mid):
            b = 'no_message_id'
        elif k in inbox:
            if not inbox[k]['seen']:
                b = 'unread_in_gmail'
            else:
                old = (now - float(e.get('date_ts') or 0)) > REFRESH_DAYS * 86400
                b = 'read_in_gmail_old' if old else 'read_in_gmail_recent'
        elif k in allm:
            r = allm[k]
            if '\\Inbox' in r['labels']:          # in Inbox per labels but beyond the Inbox scan
                b = 'unread_in_gmail' if not r['seen'] else 'read_in_gmail_old'
            else:
                b = 'archived_in_gmail_read' if r['seen'] else 'archived_in_gmail_unread'
        elif k in gone:
            b = 'trash_or_spam'
        else:
            b = 'not_found'
        buckets[b].append(e)
    return buckets


def thread_check(ats_rows, gmail_rows):
    """Gmail conversations the ATS splits, and ATS threads that mix Gmail conversations.
    ats_rows: [{'msg_id','thread_id'}]; gmail_rows: scan rows with 'thrid'."""
    g = {norm_mid(r['mid']): r['thrid'] for r in gmail_rows if r['mid'] and r['thrid']}
    by_g, by_a = {}, {}
    for e in ats_rows:
        k = norm_mid(e.get('msg_id'))
        if k not in g or not e.get('thread_id'):
            continue
        by_g.setdefault(g[k], set()).add(e['thread_id'])
        by_a.setdefault(e['thread_id'], set()).add(g[k])
    return {'matched_conversations': len(by_g),
            'gmail_conversations_split': sum(1 for v in by_g.values() if len(v) > 1),
            'ats_threads_mixing': sum(1 for v in by_a.values() if len(v) > 1)}


def verdicts(r):
    """Plain-language findings, most important first: [(level, text)]."""
    out = []
    b = r['unread_check']['buckets']
    n = r['unread_check']['checked']
    ats_unread, g = r['ats']['inbox_unread'], r['gmail']
    if n:
        top = sorted(((len(v) if isinstance(v, list) else v, k) for k, v in b.items()), reverse=True)
        names = {'unread_in_gmail': 'are really unread in Gmail too',
                 'read_in_gmail_recent': 'were read in Gmail in the last %d days, but the ATS did not pick that up' % REFRESH_DAYS,
                 'read_in_gmail_old': 'were read in Gmail but are older than %d days, so the sync never updates them' % REFRESH_DAYS,
                 'archived_in_gmail_read': 'were archived (or filtered out of the Inbox) in Gmail and read there; the ATS still shows them in its Inbox',
                 'archived_in_gmail_unread': 'were archived (or filtered out of the Inbox) in Gmail but are still unread there',
                 'trash_or_spam': 'are in Gmail\'s Trash or Spam',
                 'not_found': 'were not found in the Gmail folders scanned (deleted, or older than the scan reached)',
                 'no_message_id': 'have no Message-ID, so they cannot be matched to Gmail'}
        lines = ['%d %s' % (c, names[k]) for c, k in top if c]
        out.append(('bad' if b['unread_in_gmail'] < n else 'ok',
                    'Of the %d mails the ATS counts as unread in its Inbox: %s.' % (n, '; '.join(lines))))
    if g.get('inbox_unread_conversations') is not None and r['ats'].get('inbox_unread_threads') is not None:
        out.append(('warn', 'Gmail shows unread CONVERSATIONS (%d in the Inbox, %d unread messages); the ATS chip counts '
                            'MESSAGES (%d, in %d threads).' % (g['inbox_unread_conversations'], g['inbox']['unseen'],
                                                               ats_unread, r['ats']['inbox_unread_threads'])))
    cov = r['coverage']
    left = r.get('backfill_left') or 0
    if left:
        out.append(('warn', 'History download: %d older Gmail mails are still on their way into the ATS (about %d '
                            'minutes at 100 every 2 minutes). Missing-mail numbers below shrink as it runs.'
                            % (left, max(2, -(-left // 100) * 2))))
    if cov.get('gmail_inbox_missing_in_ats'):
        out.append(('bad', '%d of the %d newest mails in Gmail\'s Inbox are not in the ATS at all (oldest missing: %s). '
                           '%s' % (cov['gmail_inbox_missing_in_ats'], cov['gmail_inbox_scanned'], cov.get('oldest_missing') or '?',
                                   'The history download is bringing them in.' if left else
                                   'The history download queues them at the next full Gmail mirror pass.')))
    if g.get('starred') and not r['ats']['starred']:
        out.append(('bad', 'Gmail has %d starred mails; the ATS has none (stars are not synced).' % g['starred']['messages']))
    if g.get('drafts') and g['drafts']['messages'] > r['ats']['drafts']:
        out.append(('warn', 'Gmail has %d drafts; the ATS has %d (Gmail drafts are not synced).' % (g['drafts']['messages'], r['ats']['drafts'])))
    if g.get('labels'):
        out.append(('warn', '%d Gmail labels (%s) have no place in the ATS.' % (
            len(g['labels']), ', '.join('%s %d' % (x['name'], x['messages']) for x in g['labels'][:6]))))
    t = r.get('threads') or {}
    if t.get('gmail_conversations_split') or t.get('ats_threads_mixing'):
        out.append(('warn', 'Threads: %d Gmail conversations are split into several ATS threads and %d ATS threads mix '
                            'several Gmail conversations (out of %d compared).' % (
                                t['gmail_conversations_split'], t['ats_threads_mixing'], t['matched_conversations'])))
    mi = (r.get('mirror') or {})
    ms = mi.get('summary') or {}
    if ms.get('skipped'):
        out.append(('warn', 'Gmail mirror skipped: %s' % ms['skipped']))
    elif ms:
        when = datetime.datetime.fromtimestamp(float(mi.get('at') or 0)).strftime('%d %b %H:%M') if mi.get('at') else '?'
        out.append(('ok', 'Gmail mirror last ran %s: %d mails matched; marked read %d, unread %d, starred %d, unstarred %d, '
                          'archived %d, back in Inbox %d, to Trash %d, threads fixed %d.' % (
                              when, ms.get('mapped', 0), ms.get('read', 0), ms.get('unread', 0), ms.get('starred', 0),
                              ms.get('unstarred', 0), ms.get('archived', 0), ms.get('unarchived', 0), ms.get('deleted', 0),
                              ms.get('rethreaded', 0))))
        if ms.get('delete_guard'):
            out.insert(0, ('bad', 'The Gmail mirror found %d mails missing from Gmail, too many to be safe, so it deleted '
                                  'none. Check that this mailbox is connected to the right Gmail account.' % ms['delete_guard']))
    else:
        out.append(('warn', 'The Gmail mirror has not run for this mailbox yet. It runs with the next sync.'))
    st = r.get('sync') or {}
    if st.get('last_error'):
        out.append(('bad', 'Last sync error: %s' % st['last_error']))
    if r.get('limits_hit'):
        out.append(('warn', 'Scan limits were reached (%s); counts for older mail are partial.' % ', '.join(r['limits_hit'])))
    return out


# ══════════════════════════════════════════════════════════════════════════
#  ATS side
# ══════════════════════════════════════════════════════════════════════════
def ats_side(conn, oid, uid):
    w, p = 'owner_id=? AND COALESCE(user_id,0)=?', [oid, uid]
    live = ' AND COALESCE(is_deleted,0)=0 AND COALESCE(is_archived,0)=0'
    one = lambda extra, *a: conn.execute('SELECT COUNT(*) FROM emails WHERE ' + w + extra, p + list(a)).fetchone()[0]
    folders = {}
    for r in conn.execute('SELECT folder, COUNT(*) n, MIN(NULLIF(date_ts,0)) lo, MAX(date_ts) hi FROM emails WHERE '
                          + w + ' AND COALESCE(is_deleted,0)=0 GROUP BY folder', p):
        folders[r['folder'] or '?'] = {'messages': r['n'], 'oldest': _day(r['lo']), 'newest': _day(r['hi'])}
    unread_rows = conn.execute(
        "SELECT id, msg_id, date_ts, subject, from_addr, thread_id FROM emails WHERE " + w + live +
        " AND is_read=0 AND folder='Inbox' ORDER BY date_ts DESC LIMIT ?", p + [ATS_UNREAD_MAX]).fetchall()
    return {
        'total': one(''),
        'inbox_unread': one(live + " AND is_read=0 AND folder='Inbox'"),
        'inbox_unread_threads': conn.execute("SELECT COUNT(DISTINCT COALESCE(NULLIF(thread_id,''), msg_id)) FROM emails WHERE "
                                             + w + live + " AND is_read=0 AND folder='Inbox'", p).fetchone()[0],
        'archived': one(' AND COALESCE(is_deleted,0)=0 AND COALESCE(is_archived,0)=1'),
        'trash': one(' AND COALESCE(is_deleted,0)=1'),
        'starred': one(' AND COALESCE(is_deleted,0)=0 AND COALESCE(is_starred,0)=1'),
        'drafts': one(live + " AND folder='Drafts'"),
        'threads': conn.execute("SELECT COUNT(DISTINCT thread_id) FROM emails WHERE " + w + " AND COALESCE(is_deleted,0)=0", p).fetchone()[0],
        'no_message_id': one(" AND (COALESCE(msg_id,'')='' OR msg_id LIKE 'Inbox:%' OR msg_id LIKE 'Sent:%')"),
        'folders': folders,
    }, [dict(r) for r in unread_rows]


def _backfill_left(conn, oid, uid):
    try:
        from modules.mail_mirror import queue_left
        return queue_left(conn, oid, uid)
    except Exception:
        return 0


def _mirror_status(conn, oid, uid):
    try:
        from modules.mail_mirror import last_summary
        return last_summary(conn, oid, uid)
    except Exception:
        return {}


def _sync_status(conn, oid, uid):
    try:
        r = conn.execute('SELECT * FROM mail_sync_status WHERE company_id=? AND user_id=?', (oid, uid)).fetchone()
    except Exception:
        return {}
    if not r:
        return {}
    return {'last_ok_at': r['last_ok_at'] or '', 'last_try_at': r['last_try_at'] or '',
            'last_error': r['last_error'] or '', 'fails': r['fails'] or 0}


# ══════════════════════════════════════════════════════════════════════════
#  The whole run
# ══════════════════════════════════════════════════════════════════════════
def _connect(oid, uid):
    """(IMAP connection, error). Kept separate so tests can swap in a fake mailbox."""
    from modules.mail_power import _imap_login
    core = _core()
    with core.tenant_pin(oid), core.mail_sender(uid):
        email = core.get_setting('smtp_email', '') or ''
        try:
            M, err = _imap_login()
        except Exception as e:
            return None, 'Could not open the Gmail mailbox: %s' % str(e)[:200], email
    return M, err, email


def run(conn, M, oid, uid, now=None):
    t0 = time.time()
    now = now or time.time()
    ats, unread = ats_side(conn, oid, uid)
    special, label_names = list_folders(M)
    limits = []

    g = {'folders_found': sorted(special.keys())}
    for k in ('inbox', 'all', 'sent', 'drafts', 'starred', 'important', 'trash', 'spam'):
        if k in special:
            g[k] = status(M, special[k])
    g['labels'] = []
    for name in label_names[:60]:
        st = status(M, name)
        if st:
            from modules.mail_mirror import mutf7_decode
            g['labels'].append({'name': mutf7_decode(name), 'messages': st['messages'], 'unseen': st['unseen']})
    g['labels'].sort(key=lambda x: -x['messages'])

    inbox_rows, inbox_total, cut = scan(M, special['inbox'], SCAN_INBOX)
    if cut:
        limits.append('Inbox: newest %d of %d' % (SCAN_INBOX, inbox_total))
    g['inbox_unread_conversations'] = len({r['thrid'] for r in inbox_rows if not r['seen'] and r['thrid']})

    oldest = min([float(e['date_ts'] or 0) for e in unread if e.get('date_ts')] or [now])
    since = datetime.date.fromtimestamp(oldest) - datetime.timedelta(days=1)
    all_rows = []
    if 'all' in special and unread:
        all_rows, all_total, cut = scan(M, special['all'], SCAN_ALL, since=since, labels=True)
        if cut:
            limits.append('All Mail: newest %d of %d since %s' % (SCAN_ALL, all_total, since.isoformat()))
    gone_rows = []
    for k in ('trash', 'spam'):
        if k in special and unread:
            rows, tot, cut = scan(M, special[k], SCAN_TRASH, since=since)
            gone_rows.extend(rows)
            if cut:
                limits.append('%s: newest %d of %d' % (k.title(), SCAN_TRASH, tot))

    buckets = classify(unread, inbox_rows, all_rows, gone_rows, now)
    sample = lambda lst: [{'id': e['id'], 'date': _day(e.get('date_ts')), 'from': e.get('from_addr') or '',
                           'subject': (e.get('subject') or '')[:90]} for e in lst[:SAMPLE]]

    # coverage: newest Gmail Inbox mails the ATS does not have
    have = {norm_mid(r[0]) for r in conn.execute(
        'SELECT msg_id FROM emails WHERE owner_id=? AND COALESCE(user_id,0)=?', (oid, uid)) if r[0]}
    missing = [r for r in inbox_rows if r['mid'] and norm_mid(r['mid']) not in have]
    try:
        win = int(core_setting('email_sync_days', '90') or 90)
    except (TypeError, ValueError):
        win = 90
    cov = {'gmail_inbox_scanned': len(inbox_rows), 'gmail_inbox_missing_in_ats': len(missing),
           'window': '30 days on each sync (%d on the first one), at most 1,500 mails per folder' % win}
    if missing:
        cov['oldest_missing'] = _oldest_missing(M, special['inbox'], missing)

    ats_rows = [dict(r) for r in conn.execute(
        "SELECT msg_id, thread_id FROM emails WHERE owner_id=? AND COALESCE(user_id,0)=? AND COALESCE(is_deleted,0)=0",
        (oid, uid))]
    report = {
        'ok': True, 'read_only': True,
        'ats': ats, 'gmail': g, 'coverage': cov,
        'unread_check': {'checked': len(unread), 'capped': ats['inbox_unread'] > len(unread),
                         'buckets': {k: len(v) for k, v in buckets.items()},
                         'samples': {k: sample(v) for k, v in buckets.items() if v}},
        'threads': thread_check(ats_rows, inbox_rows + all_rows),
        'sync': _sync_status(conn, oid, uid),
        'mirror': _mirror_status(conn, oid, uid),
        'backfill_left': _backfill_left(conn, oid, uid),
        'limits_hit': limits,
        'seconds': round(time.time() - t0, 1),
    }
    report['verdicts'] = [{'level': a, 'text': b} for a, b in verdicts(report)]
    return report


def core_setting(key, default=''):
    try:
        return _core().get_setting(key, default)
    except Exception:
        return default


def _oldest_missing(M, inbox, missing):
    """Date of the oldest Gmail Inbox mail the ATS lacks. Scan rows come in UID
    order (oldest first), so the first missing ones are the oldest."""
    import email as emaillib
    import email.utils
    try:
        M.select(_q(inbox), readonly=True)
        for r in missing[:3]:
            mid = r['mid'].replace('"', '')
            typ, d = M.uid('SEARCH', None, '(HEADER Message-ID "%s")' % mid)
            if typ != 'OK' or not d or not d[0]:
                continue
            typ, h = M.uid('FETCH', d[0].split()[0].decode(), '(BODY.PEEK[HEADER.FIELDS (DATE)])')
            for part in h or []:
                if isinstance(part, tuple):
                    dt = email.utils.parsedate_to_datetime(emaillib.message_from_bytes(part[1]).get('Date'))
                    return dt.strftime('%Y-%m-%d')
    except Exception:
        pass
    return ''


@bp.route('/sync-diagnosis', methods=['GET'])
@login_required
def sync_diagnosis():
    core = _core()
    oid = int(effective_company_id() or 0)
    uid = int(core._box_uid() or 0)
    if uid == 0 and not is_company_admin():
        return jsonify({'ok': False, 'error': 'Only an admin can check the company mailbox. Open your own mailbox to check that one.'}), 403
    M, err, addr = _connect(oid, uid)
    if M is None:
        return jsonify({'ok': False, 'error': err or 'This mailbox is not connected.'}), 400
    conn = get_db()
    try:
        rep = run(conn, M, oid, uid)
        rep['mailbox'] = addr
        rep['box'] = 'me' if uid else 'company'
        return jsonify(rep)
    except Exception as e:
        print('[mail-diag] failed: %s: %s' % (type(e).__name__, e))
        return jsonify({'ok': False, 'error': 'The check stopped: %s' % str(e)[:200]}), 502
    finally:
        conn.close()
        try:
            M.logout()
        except Exception:
            pass
