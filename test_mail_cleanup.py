"""
Clean up the old Gmail copy (modules/mail_cleanup.py). Made-up people only.
Run:   pytest test_mail_cleanup.py -q
"""
import os
import time

import pytest

from test_mail_light import srv, client, CO, CO_B, ADMIN, ADMIN_B, RIYA, CAND, ME  # noqa: F401  (fixture)

URL = '/api/admin/email-cleanup'


def put_file(srv, co, name, old=True):
    d = os.path.join(srv.EMAIL_ATTACH_DIR, str(co)); os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name)
    with open(p, 'wb') as f:
        f.write(b'x' * 2048)
    if old:
        os.utime(p, (time.time() - 5 * 86400,) * 2)
    return p


@pytest.fixture
def old(srv):
    """A mailbox as the Email Box left it, in two workspaces that share one file."""
    c = srv.get_db()
    for t in ('emails', 'email_attachments'):
        c.execute('DELETE FROM %s WHERE owner_id IN (?,?)' % t, (CO, CO_B))
    c.execute("DELETE FROM tenant_settings WHERE key='mail_keep_domains'")

    def mail(co, mid, frm, to=ME, **kw):
        row = dict(owner_id=co, msg_id=mid, folder='Sent' if frm == ME else 'Inbox', from_addr=frm, to_addr=to, subject='S',
                   body='words', body_html='<p>words</p>', date_ts=time.time(), date_str='Fri, 25 Dec 2026', user_id=0)
        row.update(kw)
        return c.execute('INSERT INTO emails (%s) VALUES (%s)' % (','.join(row), ','.join('?' * len(row))), list(row.values())).lastrowid

    def att(co, eid, path, created='2026-01-01T00:00:00'):
        return c.execute("INSERT INTO email_attachments (owner_id,email_id,filename,path,created_at) VALUES (?,?,?,?,?)",
                         (co, eid, os.path.basename(path), path, created)).lastrowid
    f = {k: put_file(srv, CO, k + '.pdf') for k in ('bank', 'cv', 'shared', 'draft', 'abandoned', 'orphan')}
    f['fresh'] = put_file(srv, CO, 'fresh.pdf', old=False)
    ids = {}
    ids['bank'] = mail(CO, '<bank>', 'alerts@bank.test')
    ids['asha'] = mail(CO, '<asha>', 'asha@example.com', candidate_id=CAND)
    ids['html'] = mail(CO, '<html>', 'vik@zed.test', body='', body_html='<p>Please <b>share</b> profiles</p>')
    ids['ats'] = mail(CO, '<ats>', ME, to='x@nowhere.test', date_str='2026-12-20T10:00:00')
    ids['trash'] = mail(CO, '<trash>', 'asha@example.com', is_deleted=1)
    ids['newco'] = mail(CO, '<newco>', ME, to='boss@forgotten-client.test')
    ids['private'] = mail(CO, '<private>', 'mum@family.test', user_id=RIYA)
    att(CO, ids['bank'], f['bank']); att(CO, ids['asha'], f['cv']); att(CO, ids['bank'], f['shared'])
    d = att(CO, None, f['draft'])
    att(CO, None, f['abandoned']); att(CO, None, f['fresh'], created=srv.ts())
    ids['draft'] = mail(CO, '', ME, to='', folder='Drafts', is_draft=1, attach_ids='[%d]' % d)
    ids['b'] = mail(CO_B, '<bank>', 'alerts@bank.test'); att(CO_B, ids['b'], f['shared'])
    c.commit(); c.close()
    yield f, ids
    for p in f.values():
        if os.path.exists(p):
            os.remove(p)
    c = srv.get_db()
    for t in ('emails', 'email_attachments'):
        c.execute('DELETE FROM %s WHERE owner_id IN (?,?)' % t, (CO, CO_B))
    c.commit(); c.close()


def left(srv, co=CO):
    c = srv.get_db()
    out = {r['msg_id'] or 'draft': dict(r) for r in c.execute('SELECT * FROM emails WHERE owner_id=?', (co,))}
    c.close()
    return out


def clean(c, upto):
    tot = {'mails': 0, 'files': 0}
    for step in ('mails', 'files'):
        after, done = 0, False
        while not done:
            r = c.post(URL + '/run', json={'confirm': 'DELETE', 'step': step, 'after': after, 'upto': upto}).get_json()
            assert r['ok'], r
            after, done = r['after'], r['done']
            tot['mails'] += r['mails']; tot['files'] += r['files']
    return tot


def test_preview_changes_nothing_and_shows_what_goes(srv, old):
    before = left(srv)
    r = client(srv, ADMIN).get(URL).get_json()
    assert r['go'] == 4 and r['trash'] == 1 and r['stay'] == 4 and r['stay_drafts'] == 1
    doms = [d['domain'] for d in r['domains']]
    assert doms[0] == 'forgotten-client.test' and 'bank.test' in doms          # written to: listed first
    assert 'family.test' not in doms                                           # a colleague's private mailbox
    assert r['files'] == 5                                                     # bank, cv, shared, abandoned, orphan
    assert left(srv) == before and all(os.path.exists(p) for p in old[0].values())


def test_clean_up(srv, old, monkeypatch):
    from modules import mail_cleanup
    monkeypatch.setattr(mail_cleanup, 'BATCH', 2)
    f, ids = old
    c = client(srv, ADMIN)
    p = c.get(URL).get_json()
    d = srv.get_db()                                   # arrives after the numbers were shown
    d.execute("INSERT INTO emails (owner_id,msg_id,folder,from_addr,to_addr,body,user_id) VALUES (?,?,?,?,?,?,0)",
              (CO, '<later>', 'Inbox', 'who@else.test', ME, 'b')); d.commit(); d.close()
    t = clean(c, p['upto'])
    assert t['mails'] == p['go']
    rows = left(srv)
    assert set(rows) == {'<asha>', '<html>', '<ats>', 'draft', '<later>'}
    assert all(not rows[m]['body_html'] for m in ('<asha>', '<html>', '<ats>'))
    assert rows['<asha>']['body'] == 'words' and 'share' in rows['<html>']['body'] and '<' not in rows['<html>']['body']
    assert rows['draft']['body_html']                  # a draft is left exactly as it was
    here = {k for k, x in f.items() if os.path.exists(x)}
    assert here == {'shared', 'draft', 'fresh'}        # shared: the other workspace still uses it
    d = srv.get_db()
    names = [r[0] for r in d.execute("SELECT filename FROM email_attachments WHERE owner_id=? AND email_id=?", (CO, ids['asha']))]
    d.close()
    assert names == ['cv.pdf']                         # the profile still shows the name
    assert '<bank>' in left(srv, CO_B)                 # the other workspace is untouched
    b = client(srv, ADMIN_B)
    clean(b, b.get(URL).get_json()['upto'])
    assert not os.path.exists(f['shared']) and left(srv, CO_B) == {}
    again = c.get(URL).get_json()
    assert again['files'] == 0 and again['text_mb'] == 0


def test_a_ticked_client_is_kept_now_and_by_the_sync(srv, old):
    c = client(srv, ADMIN)
    r = c.post(URL + '/keep', json={'domains': ['Forgotten-Client.test', 'gmail.com', 'not a domain']}).get_json()
    assert r['domains'] == ['forgotten-client.test']
    p = c.get(URL).get_json()
    assert p['go'] == 3 and p['keep_domains'] == ['forgotten-client.test']
    clean(c, p['upto'])
    assert '<newco>' in left(srv)
    from modules import mail_light
    d = srv.get_db()
    assert mail_light.wanted(mail_light.make_facts('new@forgotten-client.test', ME, '', 'Hi'), mail_light.load_known(d, CO, [ME]))
    assert not mail_light.wanted(mail_light.make_facts('new@forgotten-client.test', ME, '', 'Hi'), mail_light.load_known(d, CO_B, [ME]))
    d.close()


def test_people_profiles_were_shared_with_are_kept(srv, old):
    from modules import mail_light
    d = srv.get_db()
    d.execute("INSERT INTO client_submissions (company_id,mandate_id,to_emails,cc_emails) VALUES (?,1,?,?)",
              (CO, '["hr@shared-with.test"]', '["Cc Person <cc@second.test>"]'))
    k = mail_light.load_known(d, CO, [ME]); d.rollback(); d.close()
    assert {'shared-with.test', 'second.test'} <= k.domains


def test_nothing_without_confirm_or_rights(srv, old):
    before = left(srv)
    c = client(srv, ADMIN)
    assert c.post(URL + '/run', json={'step': 'mails', 'upto': 10 ** 9}).status_code == 400
    assert c.post(URL + '/run', json={'confirm': 'DELETE', 'step': 'mails'}).status_code == 400
    r = client(srv, RIYA)
    assert r.get(URL).status_code == 403 and r.get('/admin/email-cleanup').status_code == 403
    assert r.post(URL + '/run', json={'confirm': 'DELETE', 'step': 'mails', 'upto': 10 ** 9}).status_code == 403
    assert srv.app.test_client().post(URL + '/run', json={'confirm': 'DELETE', 'step': 'mails', 'upto': 10 ** 9}).status_code in (302, 401, 403)
    assert left(srv) == before


def test_never_deletes_outside_the_attachment_folder(srv, old, tmp_path):
    from modules import mail_cleanup
    cv = os.path.join(srv.CV_DIR, 'cleanup_test_cv.pdf')
    with open(cv, 'wb') as fh:
        fh.write(b'cv')
    assert mail_cleanup._remove(cv) == 0 and mail_cleanup._remove(os.path.join(srv.EMAIL_ATTACH_DIR, '..', 'hirelab.db')) == 0
    assert os.path.exists(cv)
    os.remove(cv)
