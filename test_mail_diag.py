"""
Email Box sync diagnosis — modules/mail_diag.py

Run:   pytest test_mail_diag.py -q

A fake Gmail (IMAP) mailbox stands in for Google. It refuses every command
that could change Gmail, so these tests also prove the check is read-only.
"""
import os
import sys
import time
import tempfile

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

CO, OTHER = 9871, 9872
ADMIN, RIYA = 98701, 98702
NOW = time.time()
DAY = 86400


# ── a fake Gmail mailbox ──────────────────────────────────────────────────
def msg(uid, mid, thrid, seen=False, labels=('\\Inbox',)):
    return {'uid': uid, 'mid': mid, 'thrid': thrid, 'seen': seen, 'labels': list(labels)}


class FakeGmail:
    WRITE = ('STORE', 'COPY', 'MOVE', 'EXPUNGE', 'APPEND', 'DELETE', 'CREATE', 'RENAME')

    def __init__(self, folders, special):
        self.folders = folders           # name -> [msg]
        self.special = special           # name -> '\\All' etc.
        self.cur = None
        self.calls = []

    def list(self):
        out = [b'(\\HasNoChildren) "/" "INBOX"']
        for name in self.folders:
            if name == 'INBOX':
                continue
            fl = '\\HasNoChildren' + ((' ' + self.special[name]) if name in self.special else '')
            out.append(('(%s) "/" "%s"' % (fl, name)).encode())
        out.append(b'(\\HasChildren \\Noselect) "/" "[Gmail]"')
        return 'OK', out

    def status(self, name, what):
        name = name.strip('"')
        ms = self.folders.get(name, [])
        return 'OK', [('"%s" (MESSAGES %d UNSEEN %d)' % (name, len(ms), sum(1 for m in ms if not m['seen']))).encode()]

    def select(self, name, readonly=False):
        assert readonly, 'the diagnosis must open Gmail folders read-only'
        self.cur = name.strip('"')
        return ('OK', [b'1']) if self.cur in self.folders else ('NO', [b''])

    def uid(self, cmd, *args):
        cmd = cmd.upper()
        self.calls.append((cmd,) + args)
        assert cmd not in self.WRITE, 'write command sent to Gmail: %s' % cmd
        ms = self.folders[self.cur]
        if cmd == 'SEARCH':
            crit = [a for a in args if a][-1]
            if crit.startswith('(HEADER'):
                want = crit.split('"')[1]
                hit = [m for m in ms if m['mid'] == want]
                return 'OK', [' '.join(str(m['uid']) for m in hit).encode()]
            return 'OK', [' '.join(str(m['uid']) for m in ms).encode()]
        if cmd == 'FETCH':
            uids = {int(x) for x in args[0].split(',')}
            what = args[1]
            assert 'BODY[' not in what.replace('BODY.PEEK[', ''), 'must use BODY.PEEK (never marks mail read)'
            out = []
            for m in ms:
                if m['uid'] not in uids:
                    continue
                if 'DATE' in what:
                    out.append((('%d (UID %d BODY[HEADER.FIELDS (DATE)] {40}' % (m['uid'], m['uid'])).encode(),
                                b'Date: Mon, 01 Sep 2025 10:00:00 +0530\r\n\r\n'))
                    continue
                lab = ''
                if 'X-GM-LABELS' in what:
                    lab = ' X-GM-LABELS (%s)' % ' '.join('"%s"' % l.replace('\\', '\\\\') if l.startswith('\\') or ' ' in l else l
                                                         for l in m['labels'])
                meta = '%d (UID %d X-GM-THRID %s%s FLAGS (%s) BODY[HEADER.FIELDS (MESSAGE-ID)] {40}' % (
                    m['uid'], m['uid'], m['thrid'], lab, '\\Seen' if m['seen'] else '')
                out.append((meta.encode(), ('Message-ID: %s\r\n\r\n' % m['mid']).encode()))
                out.append(b')')
            return 'OK', out
        raise AssertionError('unexpected UID command %s' % cmd)

    def logout(self):
        return 'BYE', []


def gmail():
    inbox = [msg(1, '<a@x>', '100'),                       # A: unread in Gmail too
             msg(2, '<b@x>', '100', seen=True),            # B: read in Gmail, recent (same Gmail thread as A)
             msg(3, '<c@x>', '300', seen=True),            # C: read in Gmail, 60 days old
             msg(4, '<new@x>', '400')]                     # in Gmail, not in the ATS
    allm = [dict(m, labels=['\\Inbox']) for m in inbox] + [
        msg(10, '<d@x>', '500', seen=True, labels=['Newsletter']),     # D: archived + read
        msg(11, '<e@x>', '600', seen=False, labels=['Notification'])]  # E: archived, unread
    return FakeGmail(
        {'INBOX': inbox, '[Gmail]/All Mail': allm, '[Gmail]/Sent Mail': [], '[Gmail]/Drafts': [msg(1, '<dr@x>', '9')] * 3,
         '[Gmail]/Starred': [msg(1, '<a@x>', '100')], '[Gmail]/Trash': [msg(1, '<f@x>', '700', seen=True)],
         '[Gmail]/Spam': [], 'Newsletter': [msg(1, '<d@x>', '500')] * 320, 'Sunil Invoice': [msg(1, '<z@x>', '1')]},
        {'[Gmail]/All Mail': '\\All', '[Gmail]/Sent Mail': '\\Sent', '[Gmail]/Drafts': '\\Drafts',
         '[Gmail]/Starred': '\\Flagged', '[Gmail]/Trash': '\\Trash', '[Gmail]/Spam': '\\Junk'})


@pytest.fixture(scope='module')
def srv():
    os.environ.setdefault('DATA_DIR', tempfile.mkdtemp(prefix='maildiag_'))
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        import server
    server.app.config['TESTING'] = True
    conn = server.get_db(); c = conn.cursor(); now = server.ts()

    def ins(t, **kw):
        c.execute(f"INSERT OR REPLACE INTO {t} ({','.join(kw)}) VALUES ({','.join('?' * len(kw))})", list(kw.values()))
    ins('companies', id=CO, name='Diag Co', status='active', created_at=now)
    for uid, un, adm in ((ADMIN, 'md_admin', 1), (RIYA, 'md_riya', 0)):
        ins('users', id=uid, username=un, password_hash='x', display_name=un, role='user', status='approved',
            company_id=CO, is_company_admin=adm, created_at=now)

    def mail(i, mid, age_days, folder='Inbox', read=0, thread='t', **kw):
        row = dict(owner_id=CO, msg_id=mid, folder=folder, from_addr='s%d@x.com' % i, from_name='S', subject='Subj %d' % i,
                   date_ts=NOW - age_days * DAY, is_read=read, thread_id=thread, user_id=0, is_deleted=0,
                   is_archived=0, is_starred=0, created_at=now, body='b')
        row.update(kw)
        ins('emails', **row)
    mail(1, '<a@x>', 1, thread='tA')
    mail(2, '<b@x>', 2, thread='tB')            # Gmail has A and B in ONE conversation (100)
    mail(3, '<c@x>', 60, thread='tC')
    mail(4, '<d@x>', 5, thread='tM')            # D and E share an ATS thread, but are 2 Gmail conversations
    mail(5, '<e@x>', 6, thread='tM')
    mail(6, '<f@x>', 7, thread='tF')
    mail(7, '<g@x>', 8, thread='tG')            # nowhere in Gmail
    mail(8, 'Inbox:12', 9, thread='tH')         # no Message-ID
    mail(9, '<s@x>', 3, folder='Sent', read=1, thread='tS')
    mail(10, '<r@x>', 3, read=1, thread='tR')   # read in the ATS: not part of the unread check
    mail(11, '<riya@x>', 1, thread='tRi', user_id=RIYA)
    conn.commit(); conn.close()
    yield server


def cl(server, uid):
    c = server.app.test_client()
    with c.session_transaction() as s:
        s['user_id'] = uid
    return c


@pytest.fixture
def fake(monkeypatch):
    from modules import mail_diag
    box = gmail()
    monkeypatch.setattr(mail_diag, '_connect', lambda oid, uid: (box, '', 'admin@hirelab.test'))
    return box


def test_every_unread_mail_lands_in_one_bucket(srv, fake):
    r = cl(srv, ADMIN).get('/api/emailbox/sync-diagnosis').get_json()
    assert r['ok'] and r['read_only'] and r['box'] == 'company'
    b = r['unread_check']['buckets']
    assert r['unread_check']['checked'] == r['ats']['inbox_unread'] == 8
    assert b == {'unread_in_gmail': 1, 'read_in_gmail_recent': 1, 'read_in_gmail_old': 1, 'archived_in_gmail_read': 1,
                 'archived_in_gmail_unread': 1, 'trash_or_spam': 1, 'not_found': 1, 'no_message_id': 1}
    assert sum(b.values()) == 8
    s = r['unread_check']['samples']
    assert s['archived_in_gmail_read'][0]['subject'] == 'Subj 4' and s['not_found'][0]['subject'] == 'Subj 7'


def test_gmail_counts_conversations_labels_and_coverage(srv, fake):
    r = cl(srv, ADMIN).get('/api/emailbox/sync-diagnosis').get_json()
    g = r['gmail']
    assert g['inbox'] == {'messages': 4, 'unseen': 2}
    assert g['inbox_unread_conversations'] == 2             # threads 100 and 400
    assert g['starred']['messages'] == 1 and g['drafts']['messages'] == 3
    assert [x['name'] for x in g['labels']][:2] == ['Newsletter', 'Sunil Invoice'] and g['labels'][0]['messages'] == 320
    assert r['ats']['starred'] == 0 and r['ats']['inbox_unread_threads'] == 7
    assert r['coverage']['gmail_inbox_missing_in_ats'] == 1 and r['coverage']['oldest_missing'] == '2025-09-01'
    t = r['threads']
    assert t['gmail_conversations_split'] == 1                # A and B: one Gmail conversation, two ATS threads
    assert t['ats_threads_mixing'] == 1                       # tM holds D and E: two Gmail conversations
    text = ' '.join(v['text'] for v in r['verdicts'])
    assert 'Of the 8 mails the ATS counts as unread' in text and 'archived' in text
    assert 'stars are not synced' in text and 'Newsletter 320' in text and 'not in the ATS at all' in text
    assert r['verdicts'][0]['level'] == 'bad'
    assert 'mirror has not run' in text


def test_nothing_is_written_to_gmail_or_the_ats(srv, fake):
    conn = srv.get_db()
    before = [tuple(x) for x in conn.execute('SELECT id, is_read, is_starred, is_archived, is_deleted, folder, thread_id FROM emails ORDER BY id')]
    conn.close()
    cl(srv, ADMIN).get('/api/emailbox/sync-diagnosis')
    conn = srv.get_db()
    after = [tuple(x) for x in conn.execute('SELECT id, is_read, is_starred, is_archived, is_deleted, folder, thread_id FROM emails ORDER BY id')]
    conn.close()
    assert before == after
    cmds = {c[0] for c in fake.calls}
    assert cmds <= {'SEARCH', 'FETCH'}                        # FakeGmail also fails on any write or non-PEEK fetch


def test_labels_are_unescaped_from_imap():
    from modules.mail_diag import parse_fetch, unquote
    assert unquote('"\\\\Inbox"') == '\\Inbox' and unquote('Newsletter') == 'Newsletter'
    assert unquote('"Sunil Invoice"') == 'Sunil Invoice'
    rows = parse_fetch([(b'1 (UID 5 X-GM-THRID 99 X-GM-LABELS ("\\\\Inbox" "\\\\Important" Newsletter "Sunil Invoice") '
                         b'FLAGS (\\Seen) BODY[HEADER.FIELDS (MESSAGE-ID)] {20}', b'Message-ID: <a@x>\r\n\r\n'), b')'])
    assert rows == [{'mid': '<a@x>', 'thrid': '99', 'seen': True,
                     'labels': ['\\Inbox', '\\Important', 'Newsletter', 'Sunil Invoice']}]


def test_access(srv, fake, monkeypatch):
    # a recruiter never reaches the company mailbox: with or without ?box=me
    # their OWN mailbox is checked, and only their own mail is counted
    for q in ('', '?box=me'):
        r = cl(srv, RIYA).get('/api/emailbox/sync-diagnosis' + q).get_json()
        assert r['ok'] and r['box'] == 'me' and r['ats']['inbox_unread'] == 1
    # an admin's own mailbox is a separate box from the company one
    mine = cl(srv, ADMIN).get('/api/emailbox/sync-diagnosis?box=me').get_json()
    assert mine['box'] == 'me' and mine['ats']['inbox_unread'] == 0
    # a mailbox that is not connected gives a plain error, not a crash
    from modules import mail_diag
    monkeypatch.setattr(mail_diag, '_connect', lambda oid, uid: (None, 'Email not configured', ''))
    res = cl(srv, ADMIN).get('/api/emailbox/sync-diagnosis')
    assert res.status_code == 400 and res.get_json()['error'] == 'Email not configured'
    assert srv.app.test_client().get('/api/emailbox/sync-diagnosis').status_code in (401, 302)


def test_mirror_lines_in_the_report(srv):
    from modules.mail_diag import verdicts
    base = {'unread_check': {'buckets': {}, 'checked': 0}, 'ats': {'inbox_unread': 0, 'starred': 0, 'drafts': 0},
            'gmail': {}, 'coverage': {}, 'threads': {}, 'sync': {}, 'limits_hit': []}
    ran = dict(base, mirror={'at': NOW, 'summary': {'mapped': 2900, 'read': 381, 'deleted': 35, 'rethreaded': 106}})
    t = [v for v in verdicts(ran)]
    assert any(l == 'ok' and 'marked read 381' in x and 'to Trash 35' in x for l, x in t)
    guard = dict(base, mirror={'at': NOW, 'summary': {'mapped': 10, 'delete_guard': 900}})
    assert verdicts(guard)[0][0] == 'bad' and '900 mails missing' in verdicts(guard)[0][1]
    skip = dict(base, mirror={'at': NOW, 'summary': {'skipped': 'not a Gmail mailbox'}})
    assert any('skipped: not a Gmail mailbox' in x for _l, x in verdicts(skip))
