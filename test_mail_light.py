"""
Email without an Email Box (modules/mail_light.py, Dec 2026).

The sync keeps only mail with a candidate or a client, text only. Sending still works.
Run:   pytest test_mail_light.py -q      (made-up people only)
"""
import email.utils
import io
import os
import re
import tempfile
import time

import pytest

CO, ADMIN, RIYA, MAND, CAND, CLIENT = 9951, 99511, 99512, 99513, 99514, 99515
CO_B, ADMIN_B = 9952, 99521
ME = 'desk@ouragency.test'
HTML = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'index.html'), encoding='utf-8').read()


def raw(mid, frm, to=ME, subject='Hello', cc='', irt='', body='Text body', attach=None, html=False):
    date = email.utils.formatdate(time.time() - 3600, localtime=True)
    head = 'From: %s\r\nTo: %s\r\n%sSubject: %s\r\nDate: %s\r\nMessage-ID: %s\r\n%s' % (
        frm, to, 'Cc: %s\r\n' % cc if cc else '', subject, date, mid, 'In-Reply-To: %s\r\n' % irt if irt else '')
    if attach:
        return (head + 'MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=b1\r\n\r\n--b1\r\nContent-Type: text/plain\r\n\r\n'
                + body + '\r\n--b1\r\nContent-Type: application/pdf; name="%s"\r\nContent-Disposition: attachment; filename="%s"\r\n'
                'Content-Transfer-Encoding: base64\r\n\r\nJVBERi0xLjQK\r\n--b1--\r\n' % (attach, attach)).encode()
    return (head + 'Content-Type: text/%s\r\n\r\n%s' % ('html' if html else 'plain', body)).encode()


class Gmail:
    """Sequence-number IMAP with a download log. Refuses every write."""
    capabilities = ('IMAP4REV1', 'X-GM-EXT-1')
    inbox, sent, log, break_headers = [], [], [], False

    def __init__(self, *a, **k):
        self.cur = []

    def login(self, u, p):
        return 'OK', [b'']

    def logout(self):
        return 'BYE', []

    def list(self, *a):
        return 'OK', [b'(\\HasNoChildren) "/" "INBOX"', b'(\\Sent) "/" "[Gmail]/Sent Mail"']

    def select(self, name, readonly=False):
        assert readonly
        self.cur = Gmail.inbox if name == 'INBOX' else Gmail.sent
        return 'OK', [b'1']

    def search(self, charset, crit):
        return 'OK', [' '.join(str(i + 1) for i in range(len(self.cur))).encode()]

    def fetch(self, nums, what):
        nums = nums.decode() if isinstance(nums, bytes) else str(nums)
        out = []
        for n in [int(x) for x in nums.split(',')]:
            m = self.cur[n - 1]
            mid = re.search(rb'Message-ID: (\S+)', m).group(1).decode()
            if 'FLAGS' in what:
                out.append(b'%d (FLAGS ())' % n)
            elif 'RFC822' in what:
                Gmail.log.append(('body', mid))
                out += [(b'%d (X-GM-THRID 77 RFC822 {%d}' % (n, len(m)), m), b')']
            elif 'FROM' in what:
                if Gmail.break_headers:
                    return 'NO', [b'']
                Gmail.log.append(('head', mid))
                out += [(b'%d (BODY[HEADER.FIELDS' % n, m.split(b'\r\n\r\n')[0] + b'\r\n\r\n'), b')']
            else:
                out += [(b'%d (BODY[HEADER.FIELDS' % n, ('Message-ID: %s\r\n\r\n' % mid).encode()), b')']
        return 'OK', out


@pytest.fixture(scope='module')
def srv():
    os.environ.setdefault('DATA_DIR', tempfile.mkdtemp(prefix='light_'))
    import contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        import server
    server.app.config['TESTING'] = True
    c = server.get_db(); now = server.ts()

    def ins(t, **kw):
        c.execute(f"INSERT OR REPLACE INTO {t} ({','.join(kw)}) VALUES ({','.join('?' * len(kw))})", list(kw.values()))
    for co, name in ((CO, 'Light Co'), (CO_B, 'Other Co')):
        ins('companies', id=co, name=name, status='active', created_at=now)
        for k, v in (('smtp_email', ME), ('smtp_app_password', 'app-pass-1234')):
            ins('tenant_settings', company_id=co, key=k, value=v)
    for uid, co, adm in ((ADMIN, CO, 1), (RIYA, CO, 0), (ADMIN_B, CO_B, 1)):
        ins('users', id=uid, username='ml%d' % uid, password_hash='x', display_name='U%d' % uid, role='user',
            status='approved', company_id=co, is_company_admin=adm, email='u%d@ouragency.test' % uid, created_at=now)
    ins('mandates', id=MAND, role='Sales Engineer', client='Zed', status='active', owner_id=CO, created_at=now)
    ins('candidates', id=CAND, owner_id=CO, mandate_id=MAND, name='Asha Made-up', email='asha@example.com', created_at=now)
    # our own address saved as a "candidate" must not pull the whole mailbox in
    ins('candidates', id=CAND + 100, owner_id=CO, mandate_id=MAND, name='Test Me', email=ME, created_at=now)
    ins('crm_clients', id=CLIENT, company_id=CO, name='Zed Ltd', created_at=now)
    ins('crm_contacts', id=CLIENT, company_id=CO, client_id=CLIENT, name='Vik', email='vik@zed.test', created_at=now)
    ins('crm_contacts', id=CLIENT + 1, company_id=CO, client_id=CLIENT, name='Free', email='free@gmail.com', created_at=now)
    ins('emails', owner_id=CO, msg_id='<ats-1@ouragency.test>', folder='Sent', from_addr=ME, to_addr='new@nowhere.test',
        subject='Intro', body='x', date_str=now, date_ts=time.time(), user_id=0, created_at=now)
    c.commit(); c.close()
    return server


@pytest.fixture(autouse=True)
def gmail(monkeypatch):
    import imaplib
    from modules import mail_light
    Gmail.inbox, Gmail.sent, Gmail.log, Gmail.break_headers = [], [], [], False
    mail_light._SKIPPED.clear()
    monkeypatch.setattr(imaplib, 'IMAP4_SSL', Gmail)
    return Gmail


def client(srv, uid):
    c = srv.app.test_client()
    with c.session_transaction() as s:
        s['user_id'] = uid
    return c


def kept(srv, co=CO):
    c = srv.get_db()
    out = {r['msg_id']: dict(r) for r in c.execute('SELECT * FROM emails WHERE owner_id=?', (co,))}
    c.close()
    return out


def files_on_disk(srv, co=CO):
    d = os.path.join(srv.EMAIL_ATTACH_DIR, str(co))
    return os.listdir(d) if os.path.isdir(d) else []


def test_only_recruiting_mail_is_kept(srv, gmail):
    gmail.inbox = [
        raw('<cand@x>', 'Asha <Asha@Example.com>', attach='Asha CV.pdf'),
        raw('<contact@x>', 'vik@zed.test'),
        raw('<colleague@x>', 'hr.head@zed.test'),                       # same company as the client contact
        raw('<cc@x>', 'boss@else.test', cc='Asha <asha@example.com>'),
        raw('<reply@x>', 'new@nowhere.test', irt='<ats-1@ouragency.test>'),
        raw('<bounce@x>', 'Mail Delivery Subsystem <mailer-daemon@googlemail.com>', subject='Delivery Status Notification'),
        raw('<bank@x>', 'alerts@bank.test', attach='statement.pdf'),
        raw('<stranger@x>', 'someone@gmail.com'),                       # gmail.com is not a client domain
        raw('<team@x>', 'u%d@ouragency.test' % RIYA),                   # our own people
    ]
    gmail.sent = [raw('<out-c@x>', ME, to='asha@example.com'), raw('<out-p@x>', ME, to='friend@home.test')]
    added, err = srv._sync_mailbox(CO)
    got = set(kept(srv))
    assert err is None and added == 7
    assert {'<cand@x>', '<contact@x>', '<colleague@x>', '<cc@x>', '<reply@x>', '<bounce@x>', '<out-c@x>'} <= got
    assert not {'<bank@x>', '<stranger@x>', '<team@x>', '<out-p@x>'} & got
    # the bodies of private mail were never even downloaded
    assert not {('body', m) for m in ('<bank@x>', '<stranger@x>', '<team@x>', '<out-p@x>')} & set(gmail.log)
    # names yes, files no
    assert files_on_disk(srv) == []
    c = srv.get_db()
    atts = [dict(r) for r in c.execute('SELECT filename, path FROM email_attachments WHERE owner_id=?', (CO,))]
    c.close()
    assert len(atts) == 1 and 'CV' in atts[0]['filename'] and atts[0]['path'] == ''
    # second pass: nothing is asked for again
    gmail.log.clear()
    assert srv._sync_mailbox(CO) == (0, None) and gmail.log == []


def test_person_added_later_still_gets_their_mail(srv, gmail):
    gmail.inbox = [raw('<late@x>', 'late@person.test')]
    assert srv._sync_mailbox(CO)[0] == 0
    c = srv.get_db()
    c.execute("INSERT INTO candidates (id,owner_id,mandate_id,name,email,created_at) VALUES (?,?,?,?,?,?)",
              (CAND + 1, CO, MAND, 'Late', 'late@person.test', srv.ts())); c.commit(); c.close()
    assert srv._sync_mailbox(CO)[0] == 1 and '<late@x>' in kept(srv)


def test_no_headers_means_nothing_is_copied(srv, gmail):
    gmail.inbox = [raw('<h1@x>', 'asha@example.com'), raw('<h2@x>', 'alerts@bank.test')]
    gmail.break_headers = True
    assert srv._sync_mailbox(CO)[0] == 0 and not any(k == 'body' for k, _ in gmail.log)
    gmail.break_headers = False
    assert srv._sync_mailbox(CO)[0] == 1


def test_text_only_and_empty_mail_is_not_fetched_twice(srv, gmail):
    gmail.inbox = [raw('<html@x>', 'asha@example.com', body='<p>Yes, <b>interested</b></p>', html=True),
                   raw('<empty@x>', 'asha@example.com', body='')]
    srv._sync_mailbox(CO)
    k = kept(srv)
    assert 'interested' in k['<html@x>']['body'] and '<' not in k['<html@x>']['body'] and not k['<html@x>']['body_html']
    gmail.log.clear(); srv._sync_mailbox(CO)
    assert gmail.log == []


def test_mail_shows_on_the_right_profiles(srv, gmail):
    gmail.inbox = [raw('<in1@x>', 'asha@example.com', subject='My CV', attach='cv.pdf'),
                   raw('<in2@x>', 'vik@zed.test', subject='Feedback')]
    gmail.sent = [raw('<gm-out@x>', ME, to='asha@example.com', subject='From Gmail')]
    srv._sync_mailbox(CO)
    admin = client(srv, ADMIN)
    msgs = {m['message_id']: m for m in admin.get('/api/candidates/%d/email-thread' % CAND).get_json()['messages']}
    assert msgs['<in1@x>']['direction'] == 'received' and msgs['<in1@x>']['files'] == ['cv.pdf']
    assert msgs['<gm-out@x>']['direction'] == 'sent' and '<in2@x>' not in msgs
    subj = lambda q='': [e['subject'] for e in admin.get('/api/crm/clients/%d/emails%s' % (CLIENT, q)).get_json()['emails']]
    assert 'Feedback' in subj() and 'My CV' not in subj()
    assert 'Feedback' in subj('?contact_id=%d' % CLIENT) and 'Feedback' not in subj('?contact_id=%d' % (CLIENT + 1))
    # another company sees nothing of this
    assert client(srv, ADMIN_B).get('/api/crm/clients/%d/emails' % CLIENT).status_code in (403, 404)
    # a recruiter has no client mail, and never the company mailbox's Sent copies
    r = client(srv, RIYA)
    assert r.get('/api/crm/clients/%d/emails' % CLIENT).status_code == 403
    c = srv.get_db(); from modules.mail_light import with_contacts
    mine = with_contacts(c, CO, ['asha@example.com'], RIYA, company_box=False); c.close()
    assert mine == []


def test_longer_address_is_not_a_match(srv):
    from modules.mail_light import with_contacts
    c = srv.get_db()
    c.execute("INSERT INTO emails (owner_id,msg_id,folder,from_addr,to_addr,subject,body,date_ts,user_id) VALUES (?,?,?,?,?,?,?,?,0)",
              (CO, '<long@x>', 'Sent', ME, 'natasha@example.com', 's', 'b', time.time())); c.commit()
    ids = {m['msg_id'] for m in with_contacts(c, CO, ['asha@example.com'])}
    c.close()
    assert '<long@x>' not in ids


def test_sending_with_a_file_works_and_leaves_nothing_on_disk(srv, monkeypatch):
    import smtplib
    out = []

    class SMTP:
        fail = False

        def __init__(self, *a, **k): pass
        def ehlo(self, *a): return 250, b''
        def starttls(self, *a, **k): return 220, b''
        def login(self, *a): return 235, b''
        def quit(self): return 221, b''
        def close(self): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False

        def sendmail(self, frm, to, msg, *a):
            if SMTP.fail:
                raise smtplib.SMTPServerDisconnected('down')
            out.append(msg if isinstance(msg, str) else msg.decode('utf-8', 'ignore'))
            return {}

        def send_message(self, msg, *a, **k):
            return self.sendmail('', '', msg.as_string())
    monkeypatch.setattr(smtplib, 'SMTP', SMTP)
    c = client(srv, ADMIN)
    up = c.post('/api/emailbox/attach', data={'file': (io.BytesIO(b'%PDF-1.4 jd'), 'JD.pdf')},
                content_type='multipart/form-data').get_json()
    aid = (up.get('attachment') or up).get('id') or up['attachments'][0]['id']
    assert len(files_on_disk(srv)) == 1
    body = {'to': 'asha@example.com', 'subject': 'JD', 'body': 'See attached', 'attachment_ids': [aid]}
    SMTP.fail = True
    assert c.post('/api/emailbox/send', json=body).status_code != 200
    assert len(files_on_disk(srv)) == 1                    # a failed send keeps the file for the retry
    SMTP.fail = False
    r = c.post('/api/emailbox/send', json=body)
    assert r.status_code == 200, r.get_json()
    assert 'JD.pdf' in out[-1] and files_on_disk(srv) == []
    d = srv.get_db()
    a = d.execute('SELECT filename, path, email_id FROM email_attachments WHERE id=?', (aid,)).fetchone(); d.close()
    assert a['filename'] == 'JD.pdf' and a['path'] == '' and a['email_id']      # the name stays with the sent mail


def test_screen_has_no_inbox_but_keeps_writing_and_campaigns():
    for gone in ('function openEmail(', 'function ebBulk(', 'gm-nav', '/emailbox/bulk', '/emailbox/counts', '>Email Box<'):
        assert gone not in HTML, gone
    for there in ('function openCompose(', 'function sendCompose(', 'function ebLoadDrafts(', '__campaigns', '__agent',
                  'openGmailWizard', 'email: openEmailBox'):
        assert there in HTML, there
