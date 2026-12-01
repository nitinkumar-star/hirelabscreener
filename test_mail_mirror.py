"""
Email Box — whole-mailbox Gmail -> ATS state mirror (modules/mail_mirror.py)

Run:   pytest test_mail_mirror.py -q

A fake Gmail (IMAP) stands in for Google and fails the test on any command
that could change Gmail.
"""
import os
import sys
import json
import time
import tempfile

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

CO, ADMIN, RIYA = 9881, 98811, 98812
NOW = time.time()
DAY = 86400


class Gm:
    """Minimal Gmail IMAP: All Mail with UIDs, FLAGS, X-GM-LABELS, X-GM-THRID; Trash; Spam."""
    WRITE = ('STORE', 'COPY', 'MOVE', 'EXPUNGE', 'APPEND', 'DELETE', 'CREATE', 'RENAME')

    def __init__(self, allmail, trash=(), uidvalidity='7', gmail=True):
        self.f = {'[Gmail]/All Mail': list(allmail), '[Gmail]/Trash': list(trash), '[Gmail]/Spam': [], 'INBOX': []}
        self.uv = uidvalidity
        self.capabilities = ('IMAP4REV1', 'X-GM-EXT-1', 'CONDSTORE') if gmail else ('IMAP4REV1',)
        self.cur = None
        self.cmds = []

    def list(self):
        return 'OK', [b'(\\HasNoChildren) "/" "INBOX"', b'(\\All \\HasNoChildren) "/" "[Gmail]/All Mail"',
                      b'(\\Trash \\HasNoChildren) "/" "[Gmail]/Trash"', b'(\\Junk \\HasNoChildren) "/" "[Gmail]/Spam"',
                      b'(\\HasNoChildren) "/" "&JxT+Dw-"']

    def select(self, name, readonly=False):
        assert readonly, 'Gmail must be opened read-only'
        self.cur = name.strip('"')
        return ('OK', [b'1']) if self.cur in self.f else ('NO', [b''])

    def response(self, code):
        return code, [self.uv.encode()]

    def uid(self, cmd, *args):
        cmd = cmd.upper()
        self.cmds.append(cmd)
        assert cmd not in self.WRITE, 'write sent to Gmail: ' + cmd
        ms = self.f[self.cur]
        if cmd == 'SEARCH':
            return 'OK', [' '.join(str(m['uid']) for m in ms).encode()]
        if cmd == 'FETCH':
            want = {int(x) for x in args[0].split(',')}
            what = args[1]
            assert 'BODY[' not in what.replace('BODY.PEEK[', '')
            out = []
            for m in ms:
                if m['uid'] not in want:
                    continue
                if 'MESSAGE-ID' in what:
                    out.append((('%d (UID %d BODY[HEADER.FIELDS (MESSAGE-ID)] {40}' % (m['uid'], m['uid'])).encode(),
                                ('Message-ID: %s\r\n\r\n' % m['mid']).encode()))
                    out.append(b')')
                else:
                    labs = ' '.join('"%s"' % l.replace('\\', '\\\\') for l in m.get('labels', []))
                    fl = ' '.join(x for x in ('\\Seen' if m.get('seen') else '', '\\Flagged' if m.get('flag') else '') if x)
                    out.append(('%d (UID %d X-GM-THRID %s X-GM-LABELS (%s) FLAGS (%s))' % (
                        m['uid'], m['uid'], m.get('thr', '1'), labs, fl)).encode())
            return 'OK', out
        raise AssertionError(cmd)


def g(uid, mid, thr, seen=False, flag=False, inbox=True, labels=()):
    return {'uid': uid, 'mid': mid, 'thr': thr, 'seen': seen, 'flag': flag,
            'labels': (['\\Inbox'] if inbox else []) + list(labels)}


@pytest.fixture(scope='module')
def srv():
    os.environ.setdefault('DATA_DIR', tempfile.mkdtemp(prefix='mirror_'))
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        import server
    server.app.config['TESTING'] = True
    conn = server.get_db(); c = conn.cursor(); now = server.ts()

    def ins(t, **kw):
        c.execute(f"INSERT OR REPLACE INTO {t} ({','.join(kw)}) VALUES ({','.join('?' * len(kw))})", list(kw.values()))
    ins('companies', id=CO, name='Mirror Co', status='active', created_at=now)
    for uid, un in ((ADMIN, 'mm_admin'), (RIYA, 'mm_riya')):
        ins('users', id=uid, username=un, password_hash='x', display_name=un, role='user', status='approved',
            company_id=CO, is_company_admin=1 if uid == ADMIN else 0, created_at=now)
    conn.commit(); conn.close()
    yield server


def mail(srv, eid, mid, folder='Inbox', age=10 * DAY, read=0, thread='t', user=0, **kw):
    conn = srv.get_db()
    row = dict(id=eid, owner_id=CO, msg_id=mid, folder=folder, from_addr='a@x.com', subject='S%d' % eid,
               date_ts=NOW - age, is_read=read, thread_id=thread, user_id=user, is_deleted=0, is_archived=0,
               is_starred=0, created_at=srv.ts(), body='b')
    row.update(kw)
    conn.execute(f"INSERT OR REPLACE INTO emails ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
    conn.commit(); conn.close()


def get(srv, eid):
    conn = srv.get_db()
    r = dict(conn.execute('SELECT * FROM emails WHERE id=?', (eid,)).fetchone())
    conn.close()
    return r


def mirror(srv, box, uid=0, now=None):
    from modules.mail_mirror import mirror as run
    conn = srv.get_db()
    try:
        return run(box, conn, CO, uid, now=now or NOW)
    finally:
        conn.close()


@pytest.fixture(scope='module')
def first(srv):
    """The company mailbox, as the Sync check found it."""
    mail(srv, 1, '<old-read@x>', age=60 * DAY, thread='conv-a')      # read in Gmail, 60 days old (the 381)
    mail(srv, 2, '<unread@x>', thread='conv-b')                       # really unread
    mail(srv, 3, '<archived@x>', thread='conv-c')                     # archived in Gmail
    mail(srv, 4, '<deleted@x>', age=40 * DAY)                         # gone from Gmail (Trash emptied)
    mail(srv, 5, '<in-trash@x>')                                      # in Gmail Trash
    mail(srv, 6, '<fresh@x>', age=600)                                # 10 minutes old, not listed yet
    mail(srv, 7, '<sent-elsewhere@x>', folder='Sent', read=1)         # never in Gmail
    mail(srv, 8, '<draft@x>', folder='Drafts', thread='conv-b', in_reply_to='<unread@x>')
    mail(srv, 9, '<starred@x>', read=1, thread='conv-mix')            # starred in Gmail
    mail(srv, 10, 'Inbox:5', age=40 * DAY)                            # no Message-ID
    mail(srv, 11, '<MiXeD@X>', read=1, thread='conv-mix')             # same ATS thread as 9, other Gmail conversation
    mail(srv, 12, '<sent@x>', folder='Sent', read=1, thread='conv-a')
    conn = srv.get_db()
    try:
        conn.execute("INSERT INTO campaign_recipients (owner_id, campaign_id, email, status, thread_id) VALUES (?,?,?,?,?)",
                     (CO, 1, 'c@x.com', 'sent', 'conv-a'))
        conn.commit()
        has_camp = True
    except Exception:
        has_camp = False
    conn.close()
    box = Gm([g(101, '<old-read@x>', '500', seen=True), g(102, '<unread@x>', '600'),
              g(103, '<archived@x>', '700', seen=True, inbox=False, labels=['Newsletter']),
              g(104, '<starred@x>', '800', seen=True, flag=True, labels=['&JxT+Dw-']),
              g(105, '<mixed@x>', '900', seen=True), g(106, '<sent@x>', '500', seen=True, inbox=False, labels=['\\Sent'])],
             trash=[g(1, '<in-trash@x>', '1', seen=True, inbox=False)])
    s = mirror(srv, box)
    return s, box, has_camp


def test_first_pass_matches_gmail(srv, first):
    s, box, _ = first
    assert get(srv, 1)['is_read'] == 1                                 # the 381: read in Gmail, however old
    assert get(srv, 2)['is_read'] == 0 and not get(srv, 2)['is_archived']
    r3 = get(srv, 3)
    assert r3['is_archived'] == 1 and r3['is_read'] == 1 and json.loads(r3['gm_labels']) == ['Newsletter']
    assert get(srv, 4)['is_deleted'] == 1 and get(srv, 5)['is_deleted'] == 1   # to the ATS Trash, restorable
    assert get(srv, 6)['is_deleted'] == 0                              # too new to judge
    assert get(srv, 7)['is_deleted'] == 0                              # Sent elsewhere, never seen in Gmail
    assert get(srv, 10)['is_deleted'] == 0                             # no Message-ID
    r9 = get(srv, 9)
    assert r9['is_starred'] == 1 and json.loads(r9['gm_labels']) == ['✔️']   # decoded label name
    assert s['read'] == 2 and s['starred'] == 1 and s['archived'] == 1 and s['deleted'] == 2
    assert s['deleted_in_trash_or_spam'] == 1 and s['delete_guard'] == 0
    assert set(box.cmds) <= {'SEARCH', 'FETCH'}


def test_threads_follow_gmail(srv, first):
    _s, _b, has_camp = first
    assert get(srv, 1)['thread_id'] == get(srv, 12)['thread_id'] == 'gm-500'   # same Gmail conversation
    assert get(srv, 9)['thread_id'] == 'gm-800' and get(srv, 11)['thread_id'] == 'gm-900'   # the mixed thread is split
    assert get(srv, 2)['thread_id'] == 'gm-600'
    assert get(srv, 8)['thread_id'] == 'gm-600'                       # the ATS draft follows its conversation
    assert get(srv, 7)['thread_id'] == 't'                            # nothing to follow: left alone
    assert has_camp, 'campaign_recipients insert failed; the campaign part was not tested'
    if has_camp:
        conn = srv.get_db()
        assert conn.execute("SELECT thread_id FROM campaign_recipients WHERE owner_id=?", (CO,)).fetchone()[0] == 'gm-500'
        conn.close()


def test_later_passes_apply_only_gmail_changes(srv, first):
    # inside the ATS: archive 2, star 2 (Gmail does not know yet)
    conn = srv.get_db()
    conn.execute('UPDATE emails SET is_archived=1, is_starred=1 WHERE id=2'); conn.commit(); conn.close()
    # in Gmail: 1 marked unread, 9 unstarred, 3 moved back to the Inbox
    box = Gm([g(101, '<old-read@x>', '500', seen=False), g(102, '<unread@x>', '600'),
              g(103, '<archived@x>', '700', seen=True, inbox=True), g(104, '<starred@x>', '800', seen=True, flag=False),
              g(105, '<mixed@x>', '900', seen=True), g(106, '<sent@x>', '500', seen=True, inbox=False)])
    s = mirror(srv, box)
    assert get(srv, 1)['is_read'] == 0                                # Gmail's change applied
    assert get(srv, 9)['is_starred'] == 0
    assert get(srv, 3)['is_archived'] == 0
    r2 = get(srv, 2)
    assert r2['is_archived'] == 1 and r2['is_starred'] == 1           # the ATS action is kept
    assert s['unread'] == 1 and s['unstarred'] == 1 and s['unarchived'] == 1 and s['deleted'] == 0
    # a pass with no Gmail changes changes nothing
    assert mirror(srv, box)['read'] + mirror(srv, box)['unread'] == 0


def test_mass_delete_guard(srv):
    for i in range(60):                                               # 60 mails Gmail does not have (wrong mailbox?)
        mail(srv, 200 + i, '<lost%d@x>' % i, user=RIYA)
    mail(srv, 300, '<kept@x>', user=RIYA)
    s = mirror(srv, Gm([g(1, '<kept@x>', '5')]), uid=RIYA)
    assert s['delete_guard'] == 60 and s['deleted'] == 0
    assert get(srv, 200)['is_deleted'] == 0


def test_uidvalidity_change_maps_again(srv, first):
    box = Gm([g(901, '<old-read@x>', '500', seen=True), g(902, '<unread@x>', '600'),
              g(903, '<archived@x>', '700', seen=True, inbox=True), g(904, '<starred@x>', '800', seen=True),
              g(905, '<mixed@x>', '900', seen=True), g(906, '<sent@x>', '500', seen=True, inbox=False)], uidvalidity='8')
    s = mirror(srv, box)
    assert s['deleted'] == 0 and get(srv, 1)['gm_uid'] == 901 and get(srv, 1)['is_read'] == 1


def test_not_gmail_is_skipped_and_failures_never_stop_the_sync(srv):
    from modules.mail_mirror import run_if_due, due
    assert mirror(srv, Gm([], gmail=False)) == {'skipped': 'not a Gmail mailbox'}

    class Broken(Gm):
        def uid(self, cmd, *a):
            raise OSError('connection reset')
    conn = srv.get_db()
    conn.execute('DELETE FROM mail_mirror_state WHERE company_id=?', (CO,)); conn.commit()
    assert due(conn, CO, 0, minutes=10)
    assert run_if_due(Broken([]), conn, CO, 0) is None               # logged, not raised
    conn.close()


def test_due_waits_between_full_passes(srv, first):
    from modules.mail_mirror import due
    conn = srv.get_db()
    mirror(srv, Gm([g(101, '<old-read@x>', '500', seen=True)]), uid=ADMIN)
    assert not due(conn, CO, ADMIN, minutes=10)                        # just ran
    conn.execute('UPDATE mail_mirror_state SET last_full_at=? WHERE company_id=? AND user_id=?', (time.time() - 700, CO, ADMIN))
    conn.commit()
    assert due(conn, CO, ADMIN, minutes=10)
    conn.close()


def test_fix_threads_keeps_gmail_conversations(srv, first):
    c = srv.app.test_client()
    with c.session_transaction() as s:
        s['user_id'] = ADMIN
    r = c.post('/api/emailbox/rethread', json={})
    assert r.status_code == 200
    assert get(srv, 9)['thread_id'] == 'gm-800' and get(srv, 11)['thread_id'] == 'gm-900'


def test_mutf7():
    from modules.mail_mirror import mutf7_decode
    assert mutf7_decode('&JxT+Dw-') == '✔️'
    assert mutf7_decode('Calling &- Coordination') == 'Calling & Coordination'
    assert mutf7_decode('Newsletter') == 'Newsletter'
    assert mutf7_decode('&AOk-t&AOk-') == 'été'


# ── end to end: the real sync loop against a fake Gmail ───────────────────
CO2 = 9891


class FullGmail:
    """Enough of Gmail's IMAP for server._sync_mailbox_impl: sequence-number commands
    for INBOX / Sent / Trash, UID commands for the mirror. Refuses every write."""
    capabilities = ('IMAP4REV1', 'X-GM-EXT-1')
    folders = {}

    def __init__(self, host, port=993, timeout=None):
        self.cur = None

    def login(self, u, p):
        return 'OK', [b'logged in']

    def logout(self):
        return 'BYE', []

    def list(self, *a):
        return 'OK', [b'(\\HasNoChildren) "/" "INBOX"', b'(\\All \\HasNoChildren) "/" "[Gmail]/All Mail"',
                      b'(\\Sent \\HasNoChildren) "/" "[Gmail]/Sent Mail"', b'(\\Trash \\HasNoChildren) "/" "[Gmail]/Trash"']

    def select(self, name, readonly=False):
        assert readonly, 'Gmail must be opened read-only'
        self.cur = name.strip('"')
        return ('OK', [b'1']) if self.cur in self.folders else ('NO', [b''])

    def response(self, code):
        return code, [b'1']

    def _ms(self):
        return self.folders.get(self.cur, [])

    def search(self, charset, crit):
        return 'OK', [' '.join(str(i + 1) for i in range(len(self._ms()))).encode()]

    def _raw(self, m):
        return ('From: Client <client@x.com>\r\nTo: me@hirelab.test\r\nSubject: %s\r\nDate: %s\r\nMessage-ID: %s\r\n\r\nHello'
                % (m['subject'], m['date'], m['mid'])).encode()

    def fetch(self, seqs, what):
        ms, out = self._ms(), []
        seqs = seqs.decode() if isinstance(seqs, bytes) else str(seqs)
        for n in [int(x) for x in seqs.split(',')]:
            m = ms[n - 1]
            if 'MESSAGE-ID' in what:
                out += [(('%d (BODY[HEADER.FIELDS (MESSAGE-ID)] {40}' % n).encode(), ('Message-ID: %s\r\n\r\n' % m['mid']).encode()), b')']
            elif 'RFC822' in what:
                raw = self._raw(m)
                out += [(('%d (X-GM-THRID %s RFC822 {%d}' % (n, m['thr'], len(raw))).encode(), raw), b')']
            elif 'FLAGS' in what:
                out.append(('%d (FLAGS (%s))' % (n, '\\Seen' if m['seen'] else '')).encode())
        return 'OK', out

    def uid(self, cmd, *args):
        cmd = cmd.upper()
        assert cmd in ('SEARCH', 'FETCH'), 'write sent to Gmail: ' + cmd
        ms = self._ms()
        if cmd == 'SEARCH':
            return 'OK', [' '.join(str(m['uid']) for m in ms).encode()]
        want, what, out = {int(x) for x in args[0].split(',')}, args[1], []
        for m in ms:
            if m['uid'] not in want:
                continue
            if 'MESSAGE-ID' in what:
                out += [(('%d (UID %d BODY[HEADER.FIELDS (MESSAGE-ID)] {40}' % (m['uid'], m['uid'])).encode(),
                         ('Message-ID: %s\r\n\r\n' % m['mid']).encode()), b')']
            else:
                labs = ' '.join('"%s"' % l.replace('\\', '\\\\') for l in m['labels'])
                out.append(('%d (UID %d X-GM-THRID %s X-GM-LABELS (%s) FLAGS (%s))' % (
                    m['uid'], m['uid'], m['thr'], labs, '\\Seen' if m['seen'] else '')).encode())
        return 'OK', out


def test_real_sync_uses_gmail_threads_and_mirrors_old_mail(srv, monkeypatch):
    import imaplib
    import email.utils
    conn = srv.get_db(); now = srv.ts()
    conn.execute("INSERT OR REPLACE INTO companies (id, name, status, created_at) VALUES (?,?,?,?)", (CO2, 'E2E Co', 'active', now))
    for k, v in (('smtp_email', 'me@hirelab.test'), ('smtp_app_password', 'app-pass-1234'), ('imap_host', 'imap.gmail.com')):
        conn.execute("INSERT OR REPLACE INTO tenant_settings (company_id,key,value) VALUES (?,?,?)", (CO2, k, v))
    conn.execute("INSERT INTO emails (owner_id, msg_id, folder, from_addr, subject, date_ts, is_read, thread_id, user_id, "
                 "is_deleted, is_archived, is_starred, created_at, body) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (CO2, '<old@x>', 'Inbox', 'client@x.com', 'Old', NOW - 60 * DAY, 0, 'conv-old', 0, 0, 0, 0, now, 'b'))
    conn.commit(); conn.close()
    recent = email.utils.formatdate(NOW - 2 * DAY, localtime=True)
    new = {'uid': 2, 'mid': '<new@x>', 'thr': '4242', 'seen': False, 'labels': ['\\Inbox'], 'subject': 'Interview Schedule', 'date': recent}
    old = {'uid': 1, 'mid': '<old@x>', 'thr': '1111', 'seen': True, 'labels': ['\\Inbox'], 'subject': 'Old',
           'date': email.utils.formatdate(NOW - 60 * DAY, localtime=True)}
    FullGmail.folders = {'INBOX': [new], '[Gmail]/All Mail': [old, new], '[Gmail]/Sent Mail': [], '[Gmail]/Trash': []}
    monkeypatch.setattr(imaplib, 'IMAP4_SSL', FullGmail)
    added, err = srv._sync_mailbox(CO2)
    assert err is None and added == 1
    conn = srv.get_db()
    rows = {r['msg_id']: dict(r) for r in conn.execute('SELECT * FROM emails WHERE owner_id=?', (CO2,))}
    conn.close()
    assert rows['<new@x>']['thread_id'] == 'gm-4242'                  # Gmail's conversation from the first sync
    assert rows['<old@x>']['is_read'] == 1                            # read in Gmail 60 days ago: now read here
    assert rows['<old@x>']['thread_id'] == 'gm-1111' and rows['<old@x>']['gm_uid'] == 1
