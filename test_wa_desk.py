"""
WhatsApp Desk (modules/wa_desk.py): numbers per caller, who sees which chat, the
24-hour rule, templates, statuses, STOP, handover. Meta is replaced by a fake.

Run:   pytest test_wa_desk.py -q
"""
import datetime
import hashlib
import hmac
import json

import pytest

from test_call_desk import ADMIN, CAL, CAL2, CO, FOREIGN, OTHER, OWNER, PLAIN, SRC, WED_11, srv, w  # noqa: F401 (fixtures)

SECRET = 'app-secret-for-tests'
WABA = '100200300400'


class Meta:
    """Answers like graph.facebook.com and remembers what was asked."""
    def __init__(self):
        self.calls, self.n, self.fail, self.numbers = [], 0, None, ['111', '222']
        self.tpl = {}

    def __call__(self, method, path, token, **kw):
        self.calls.append((method, path, token, kw.get('json')))
        if token.startswith('bad'):
            return 401, {'error': {'code': 190, 'message': 'x'}}
        if path.endswith('/messages'):
            if self.fail:
                return self.fail
            self.n += 1
            return 200, {'messages': [{'id': f'wamid.out{self.n}'}]}
        if path.endswith('/phone_numbers'):
            return 200, {'data': [{'id': i, 'display_phone_number': f'+91 90000 00{i}', 'verified_name': 'Test Co', 'quality_rating': 'GREEN'} for i in self.numbers]}
        if path.endswith('/message_templates'):
            if method == 'GET':
                return 200, {'data': [{'name': k, 'status': v} for k, v in self.tpl.items()]}
            self.tpl[kw['json']['name']] = 'PENDING'
            return 200, {'id': '9', 'status': 'PENDING'}
        if path.endswith('/subscribed_apps'):
            return 200, {'success': True}
        return 200, {'id': path, 'name': 'Test WABA'}

    def sent(self):
        return [c[3] for c in self.calls if c[1].endswith('/messages')]


@pytest.fixture()
def d(w, monkeypatch):  # noqa: F811
    import modules.wa_desk as wd
    monkeypatch.setenv('META_APP_SECRET', SECRET)
    c = w.srv.get_db()
    c.execute('DELETE FROM wa_messages WHERE conversation_id IN (SELECT id FROM wa_conversations WHERE company_id IN (?,?))', (CO, OTHER))
    for t in ('wa_conversations', 'wa_accounts', 'wa_numbers', 'wa_templates', 'wa_optout'):
        c.execute(f'DELETE FROM {t} WHERE company_id IN (?,?)', (CO, OTHER))
    c.commit(); c.close()
    w.meta = Meta()
    monkeypatch.setattr(wd, 'graph', w.meta)
    w.wd = wd

    def connect():
        r = w.call(ADMIN, 'POST', '/wa-desk/account', {'waba_id': WABA, 'token': 'EAA' + 'x' * 40})
        n = [x['id'] for x in r['numbers']]
        w.call(ADMIN, 'PUT', f'/wa-desk/numbers/{n[0]}', {'user_id': CAL})
        w.call(ADMIN, 'PUT', f'/wa-desk/numbers/{n[1]}', {'user_id': CAL2})
        for k, t in wd.TEMPLATES.items():
            w.call(ADMIN, 'POST', '/wa-desk/templates', {'key': k, 'body': t['body']})
        w.meta.tpl = {k: 'APPROVED' for k in w.meta.tpl}
        w.call(ADMIN, 'POST', '/wa-desk/refresh', {})
        w.team()
        return n
    w.connect = connect

    def hook(value, code=200, sig=None):
        raw = json.dumps({'entry': [{'id': WABA, 'changes': [{'field': 'messages', 'value': value}]}]}).encode()
        s = sig or 'sha256=' + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
        r = w.srv.app.test_client().post('/api/wa/webhook', data=raw, headers={'X-Hub-Signature-256': s, 'Content-Type': 'application/json'})
        assert r.status_code == code
    w.hook = hook

    def reply(text, phone='919876543210', pid='111', mid=None, **m):
        w.meta.n += 1
        now = datetime.datetime.fromisoformat(w.clock['t'])
        epoch = int((now - datetime.timedelta(hours=5, minutes=30) - datetime.datetime(1970, 1, 1)).total_seconds())
        msg = dict({'id': mid or f'wamid.in{w.meta.n}', 'from': phone, 'timestamp': str(epoch), 'type': 'text', 'text': {'body': text}}, **m)
        hook({'metadata': {'phone_number_id': pid}, 'contacts': [{'wa_id': phone, 'profile': {'name': 'Asha WA'}}], 'messages': [msg]})
    w.reply = reply
    w.status = lambda wamid, s, pid='111', **k: hook({'metadata': {'phone_number_id': pid}, 'statuses': [dict({'id': wamid, 'status': s, 'timestamp': '1'}, **k)]})
    return w


def test_intro_reply_text_and_status(d):
    d.connect()
    cid = d.add(SRC, 'Asha Verma', '98765 43210')['ids'][0]
    c = d.call(CAL, 'GET', f'/wa-desk/chat?candidate_id={cid}')
    assert c['state']['template'] == 'intro' and 'Hi Asha, I am Caller from' in c['state']['preview'] and not c['state']['can_text']
    d.call(CAL, 'POST', '/wa-desk/send', {'candidate_id': cid, 'text': 'hello'}, 409)          # no free text first
    r = d.call(CAL, 'POST', '/wa-desk/send', {'candidate_id': cid, 'template': 'intro'})
    out = d.meta.sent()[-1]
    assert out['to'] == '919876543210' and out['template']['name'] == 'job_intro_v1'
    assert [p['text'] for p in out['template']['components'][0]['parameters']][:2] == ['Asha', 'Caller']
    assert d.meta.calls[-1][1] == '111/messages'
    d.call(CAL, 'POST', '/wa-desk/send', {'candidate_id': cid, 'template': 'intro'}, 409)
    assert d.q('SELECT msg1_sent_at FROM candidates WHERE id=?', cid)[0]['msg1_sent_at'] == WED_11
    wamid = d.q('SELECT wa_message_id AS i FROM wa_messages WHERE conversation_id=?', r['chat_id'])[0]['i']
    d.status(wamid, 'read'); d.status(wamid, 'delivered')                                      # out of order
    assert d.call(CAL, 'GET', f"/wa-desk/chat?chat_id={r['chat_id']}")['messages'][0]['status'] == 'read'
    d.reply('Tell me more', type='button', button={'text': 'Tell me more'}); d.reply('And the location?')
    assert d.notes(CAL, 'wa_reply') == ['Asha Verma replied on WhatsApp']                      # once, not per line
    assert d.call(CAL, 'GET', '/wa-desk/count')['unread'] == 1
    c = d.call(CAL, 'GET', f'/wa-desk/chat?candidate_id={cid}')
    assert c['state']['can_text'] and [m['text'] for m in c['messages'][1:]] == ['Tell me more', 'And the location?']
    assert not d.call(ADMIN, 'POST', '/wa-desk/seen', {'chat_id': c['chat_id']})['cleared']    # the admin looking is not an answer
    assert d.call(CAL, 'POST', '/wa-desk/seen', {'chat_id': c['chat_id']})['cleared']
    d.call(CAL, 'POST', '/wa-desk/send', {'chat_id': c['chat_id'], 'text': 'Pune'})
    assert d.meta.sent()[-1]['text']['body'] == 'Pune'
    d.at('2026-12-24T12:00:00')
    s = d.call(CAL, 'GET', f'/wa-desk/chat?candidate_id={cid}')['state']
    assert not s['can_text'] and s['template'] == 'follow_up'


def test_who_sees_a_chat(d):
    d.connect()
    cid = d.add(SRC, 'Asha', '9876543210')['ids'][0]
    d.reply('Hi')
    chat = d.call(ADMIN, 'GET', '/wa-desk/chats')['chats'][0]
    assert chat['candidate_id'] == cid and chat['unread'] == 1
    for u, n in ((CAL, 1), (OWNER, 1), (SRC, 0), (CAL2, 0), (PLAIN, 0), (FOREIGN, 0)):
        assert len(d.call(u, 'GET', '/wa-desk/chats')['chats']) == n, u
        ok = 200 if n else 404
        d.call(u, 'GET', f"/wa-desk/chat?chat_id={chat['id']}", code=ok)
    for u in (SRC, CAL2, PLAIN, FOREIGN):
        d.call(u, 'POST', '/wa-desk/send', {'chat_id': chat['id'], 'text': 'x'}, 404)
        d.call(u, 'POST', '/wa-desk/stop', {'chat_id': chat['id']}, 404)
    assert d.meta.sent() == []


def test_handover_moves_the_chat(d):
    d.connect()
    cid = d.add(SRC, 'Asha', '9876543210')['ids'][0]
    d.call(CAL, 'POST', '/wa-desk/send', {'candidate_id': cid, 'template': 'intro'})
    d.reply('Yes')
    d.call(OWNER, 'POST', '/call-desk/handover', {'from_user': CAL, 'moves': [{'mandate_id': d.mid, 'to_user': CAL2}]})
    assert d.call(CAL, 'GET', '/wa-desk/chats')['chats'] == []
    c = d.call(CAL2, 'GET', f'/wa-desk/chat?candidate_id={cid}')
    assert len(c['messages']) == 2 and c['state']['template'] == 'new_caller' and 'in place of Caller' in c['state']['preview']
    d.call(CAL2, 'POST', '/wa-desk/send', {'chat_id': c['chat_id'], 'template': 'new_caller'})
    assert d.meta.calls[-1][1] == '222/messages'
    d.reply('ok', pid='222')
    d.reply('late reply on the old number')                       # still the same chat, told to the new caller
    c = d.call(CAL2, 'GET', f'/wa-desk/chat?candidate_id={cid}')
    assert len(c['messages']) == 5 and c['state']['can_text']


def test_same_sim_to_a_new_caller_keeps_the_chat_open(d):
    n = d.connect()
    cid = d.add(SRC, 'Asha', '9876543210')['ids'][0]
    d.call(CAL, 'POST', '/wa-desk/send', {'candidate_id': cid, 'template': 'intro'}); d.reply('Yes')
    d.call(ADMIN, 'PUT', f'/wa-desk/numbers/{n[0]}', {'user_id': CAL2}, 409)      # has one already
    d.call(ADMIN, 'PUT', f'/wa-desk/numbers/{n[1]}', {'user_id': 0})
    d.call(ADMIN, 'PUT', f'/wa-desk/numbers/{n[0]}', {'user_id': CAL2})
    d.call(OWNER, 'POST', '/call-desk/handover', {'from_user': CAL, 'moves': [{'mandate_id': d.mid, 'to_user': CAL2}]})
    assert d.call(CAL2, 'GET', f'/wa-desk/chat?candidate_id={cid}')['state']['can_text']


def test_stop_blocks_every_number_until_start(d):
    d.connect()
    cid = d.add(SRC, 'Asha', '9876543210')['ids'][0]
    d.reply('I will stop by tomorrow')
    assert d.q('SELECT * FROM wa_optout WHERE company_id=?', CO) == []
    d.reply('Stop!')
    assert d.meta.sent()[-1]['text']['body'].startswith('You will not get more')
    assert d.notes(CAL, 'wa_stop')
    n = len(d.meta.sent())
    c = d.call(CAL, 'GET', f'/wa-desk/chat?candidate_id={cid}')
    assert c['state']['stopped'] == 'candidate' and not c['state']['can_text']
    d.call(CAL, 'POST', '/wa-desk/send', {'chat_id': c['chat_id'], 'text': 'please'}, 409)
    d.call(ADMIN, 'POST', '/wa-desk/stop', {'chat_id': c['chat_id'], 'on': False}, 403)        # only they can undo it
    d.call(OWNER, 'PUT', f'/candidates/{cid}/caller', {'caller_id': CAL2})
    d.call(CAL2, 'POST', '/wa-desk/send', {'chat_id': c['chat_id'], 'template': 'new_caller'}, 409)
    assert len(d.meta.sent()) == n
    d.reply('START')
    assert d.q('SELECT * FROM wa_optout WHERE company_id=?', CO) == []


def test_failed_first_message_is_not_contact_and_can_be_sent_again(d):
    d.connect()
    cid = d.add(SRC, 'Asha', '9876543210')['ids'][0]
    d.meta.fail = (400, {'error': {'code': 131026}})
    r = d.call(CAL, 'POST', '/wa-desk/send', {'candidate_id': cid, 'template': 'intro'}, 502)
    assert 'may not be on WhatsApp' in r['error']
    d.meta.fail = None
    d.call(CAL, 'POST', '/wa-desk/send', {'candidate_id': cid, 'template': 'intro'})
    row = d.q("SELECT id, wa_message_id AS i FROM wa_messages WHERE conversation_id=? ORDER BY id DESC", r['chat_id'])[0]
    d.status(row['i'], 'failed', errors=[{'code': 131049}])
    assert d.q('SELECT msg1_sent_at AS m FROM candidates WHERE id=?', cid)[0]['m'] == ''
    assert d.notes(CAL, 'wa_failed') == ['WhatsApp message not delivered']
    d.call(SRC, 'PUT', f'/candidates/{cid}/caller', {'caller_id': CAL2})                       # sourcer may still choose


def test_no_answer_from_meta_is_not_sent_twice(d):
    d.connect()
    cid = d.add(SRC, 'Asha', '9876543210')['ids'][0]
    d.meta.fail = (0, {'error': {'message': 'Timeout'}})
    r = d.call(CAL, 'POST', '/wa-desk/send', {'candidate_id': cid, 'template': 'intro'})
    assert r['status'] == 'unsure' and r['warning']
    d.meta.fail = None
    d.call(CAL, 'POST', '/wa-desk/send', {'candidate_id': cid, 'template': 'intro'}, 409)
    mid = d.q('SELECT id FROM wa_messages WHERE conversation_id=?', r['chat_id'])[0]['id']
    d.status('wamid.late', 'delivered', biz_opaque_callback_data=str(mid))
    assert d.q('SELECT status, wa_message_id AS i, error FROM wa_messages WHERE id=?', mid) == [{'status': 'delivered', 'i': 'wamid.late', 'error': ''}]


def test_webhook_repeats_forgery_and_unknown_people(d):
    d.connect()
    d.reply('Hello', phone='919811111111', mid='wamid.same'); d.reply('Hello', phone='919811111111', mid='wamid.same')
    got = d.call(CAL, 'GET', '/wa-desk/chats')['chats']
    assert len(got) == 1 and got[0]['unread'] == 1 and not got[0]['candidate_id'] and got[0]['name'] == 'Asha WA'
    assert d.call(CAL2, 'GET', '/wa-desk/chats')['chats'] == [] == d.call(OWNER, 'GET', '/wa-desk/chats')['chats']
    d.hook({'metadata': {'phone_number_id': '111'}, 'messages': []}, code=403, sig='sha256=00')
    cid = d.add(SRC, 'Neha', '9811111111')['ids'][0]
    d.reply('Any update?', phone='919811111111')                  # now known: the old lines come along
    assert len(d.call(CAL, 'GET', f'/wa-desk/chat?candidate_id={cid}')['messages']) == 2


def test_database_trouble_asks_meta_to_repeat(d, monkeypatch):
    d.connect()
    monkeypatch.setattr(d.wd, '_incoming', lambda *a: 1 / 0)
    d.hook({'metadata': {'phone_number_id': '111'}, 'messages': [{'id': 'x'}]}, code=500)


def test_setup_rules(d):
    d.call(CAL, 'GET', '/wa-desk/setup', code=403)
    d.call(CAL, 'POST', '/wa-desk/account', {'waba_id': WABA, 'token': 'EAA' + 'x' * 40}, 403)
    assert 'expired' in d.call(ADMIN, 'POST', '/wa-desk/account', {'waba_id': WABA, 'token': 'bad' + 'x' * 40}, 400)['error']
    assert d.q('SELECT * FROM wa_accounts WHERE company_id=?', CO) == []
    n = d.connect()
    raw = d.cl(ADMIN).get('/api/wa-desk/setup').get_data(as_text=True)
    assert 'EAAx' not in raw and d.q('SELECT token FROM wa_accounts WHERE company_id=?', CO)[0]['token'].startswith('enc1:')
    # another agency can neither take these numbers nor touch them
    assert 'another workspace' in d.call(FOREIGN, 'POST', '/wa-desk/account', {'waba_id': WABA, 'token': 'EAA' + 'y' * 40}, 409)['error']
    assert d.q('SELECT * FROM wa_accounts WHERE company_id=?', OTHER) == []
    d.call(FOREIGN, 'PUT', f'/wa-desk/numbers/{n[0]}', {'user_id': FOREIGN}, 404)
    d.call(ADMIN, 'PUT', f'/wa-desk/numbers/{n[0]}', {'user_id': FOREIGN}, 400)
    d.call(ADMIN, 'POST', f'/wa-desk/numbers/{n[0]}/test', {'phone': '9876543210'})
    assert d.meta.sent()[-1]['template']['name'] == 'hello_world'
    for bad in ('{name} hi from {recruiter} for {role}. Reply STOP ok', 'Hi {name}, {recruiter} here for {role} job now', 'Hi {name}, {recruiter} {budget} {role} STOP now'):
        d.call(ADMIN, 'POST', '/wa-desk/templates', {'key': 'intro', 'body': bad}, 400)
    new = d.wd.TEMPLATES['intro']['body'].replace('We are hiring', 'We are now hiring')
    r = d.call(ADMIN, 'POST', '/wa-desk/templates', {'key': 'intro', 'body': new})
    t = r['templates'][0]
    assert t['status'] == 'PENDING' and t['in_use']                # the approved one keeps working
    assert d.wd._numbered('Hi {name}, {role} {name}') == 'Hi {{1}}, {{2}} {{1}}'
    d.call(ADMIN, 'DELETE', '/wa-desk/account')
    cid = d.add(SRC, 'Asha', '9876543210')['ids'][0]
    assert 'not connected' in d.call(CAL, 'GET', f'/wa-desk/chat?candidate_id={cid}')['state']['reason']


def test_phone_numbers(d):
    f = d.wd.wa_phone
    assert f('+91 98765-43210') == f('09876543210') == f('9876543210 / 9811111111') == '919876543210'
    assert f('') == f('12345') == f('2212345678') == '' and f('+1 415 555 0100') == '14155550100'


def test_file_from_candidate(d, monkeypatch):
    import requests
    d.connect(); d.add(SRC, 'Asha', '9876543210')
    d.reply('', type='document', document={'id': 'm1', 'filename': 'CV <x>.pdf', 'caption': 'My CV'})
    c = d.call(CAL, 'GET', '/wa-desk/chats')['chats'][0]
    m = d.call(CAL, 'GET', f"/wa-desk/chat?chat_id={c['id']}")['messages'][0]
    assert m['text'] == '[Document] My CV' and m['media']
    old = d.wd.graph
    url = {'u': 'https://evil.example.com/x'}
    monkeypatch.setattr(d.wd, 'graph', lambda me, p, t, **k: (200, {'url': url['u'], 'mime_type': 'application/pdf'}) if p == 'm1' else old(me, p, t, **k))

    class R:
        status_code = 200

        class raw:
            read = staticmethod(lambda n, decode_content=True: b'%PDF')
    asked = []
    monkeypatch.setattr(requests, 'get', lambda u, **k: asked.append(u) or R)
    p = f"/api/wa-desk/media?chat_id={c['id']}&message_id={m['id']}"
    assert d.cl(CAL).get(p).status_code == 404 and not asked       # the token never goes to another host
    url['u'] = 'https://lookaside.fbsbx.com/x'
    r = d.cl(CAL).get(p)
    assert r.data == b'%PDF' and r.headers['Content-Disposition'] == 'attachment; filename="CV _x_.pdf"'
    assert d.cl(CAL2).get(p).status_code == 404


def test_page(d):
    assert b'WhatsApp' in d.cl(CAL).get('/wa-inbox').data
    assert d.srv.app.test_client().get('/wa-inbox').status_code == 302
