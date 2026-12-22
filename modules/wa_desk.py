"""
WhatsApp Desk — a number per caller, one inbox, chats that follow the work  (Dec 2026)

Phase 2 of RECRUITER_FLOW_PLAN.md. Meta's WhatsApp Cloud API, used directly.

  Account   one WhatsApp Business Account per company (its id + access token, sealed).
  Number    a phone number of that account, given to one caller.
  Chat      wa_conversations / wa_messages, the same tables the candidate profile reads.
            A chat belongs to the CANDIDATE. Who sees it follows from who calls the
            candidate now (modules/call_desk.py), so a handover moves it whole.
  Template  the only way to write first, or after 24 hours of silence. Meta approves it.
  Stop      "STOP" from a candidate blocks every number of the company for them.

Replies here are written by people. The old AI agent (modules/wa_agent.py) is only
reached for a number that is not registered here, so it never answers these chats.

Meta calls /api/wa/webhook (wa_agent.py checks the signature) -> handle_value().

Environment: META_APP_SECRET and WA_VERIFY_TOKEN (webhook). Optional WA_GRAPH_VERSION.
"""

import datetime
import os
import re

from flask import Blueprint, Response, jsonify, redirect, request

from modules import register_migration
from modules import call_desk as cd
from modules.shared import (_core, effective_company_id, get_db, is_company_admin, log_activity,
                            login_required, real_user_id, ts)

bp = Blueprint('wa_desk', __name__, url_prefix='/api/wa-desk')
pages = Blueprint('wa_desk_pages', __name__)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

WINDOW_HOURS = 24
STOP_WORDS = {'stop', 'unsubscribe', 'stop messages', 'stop messaging me', 'opt out', 'optout', 'remove me',
              'do not message', 'dont message me', 'message mat karo', 'msg mat karo', 'band karo', 'message band karo'}
START_WORDS = {'start', 'unstop', 'subscribe'}
RANK = {'sending': 0, 'unsure': 0, 'sent': 1, 'delivered': 2, 'read': 3}

FIELDS = {'name': 'Asha', 'recruiter': 'Rahul', 'company': 'HireLab', 'role': 'Sales Manager',
          'location': 'Pune', 'old_recruiter': 'Priya'}
_STOP_LINE = 'Reply STOP if you do not want messages from us.'
TEMPLATES = {
    'intro': {
        'label': 'First message', 'name': 'job_intro', 'category': 'MARKETING',
        'body': 'Hi {name}, I am {recruiter} from {company}.\n\nWe are hiring for the role of {role}. Location: {location}.\n\n'
                'Would you like to know more? You can reply here.\n\n' + _STOP_LINE,
        'buttons': ['Tell me more', 'Not interested'], 'needs': ('name', 'recruiter', 'role')},
    'new_caller': {
        'label': 'New caller introduces themselves', 'name': 'new_recruiter', 'category': 'UTILITY',
        'body': 'Hi {name}, this is {recruiter} from {company}. I will now help you with the {role} role in place of '
                '{old_recruiter}.\n\nYou can reply to me on this number. ' + _STOP_LINE,
        'buttons': [], 'needs': ('name', 'recruiter')},
    'follow_up': {
        'label': 'Continue after 24 hours', 'name': 'chat_follow_up', 'category': 'UTILITY',
        'body': 'Hi {name}, this is {recruiter} from {company} about the {role} role.\n\nIs this a good time to continue our '
                'chat? ' + _STOP_LINE,
        'buttons': [], 'needs': ('name', 'recruiter')},
}
KINDS = {'image': 'Photo', 'document': 'Document', 'audio': 'Voice note', 'video': 'Video', 'sticker': 'Sticker',
         'location': 'Location', 'contacts': 'Contact'}
ERRORS = {
    190: 'The WhatsApp access token has expired. An admin must connect the account again.',
    10: 'The WhatsApp access token does not have permission for this.',
    131026: 'This number cannot receive the message. It may not be on WhatsApp.',
    131030: 'This is a test number, and this phone is not on its allowed list. Add it in Meta > WhatsApp > API Setup.',
    131042: 'Meta has a payment problem on this WhatsApp account. Check the payment method.',
    131047: 'More than 24 hours since their last message. Send an approved template.',
    131049: 'WhatsApp held this message back: the person got too many business messages lately. Try later.',
    131050: 'This person has turned off marketing messages from this number.',
    131056: 'Too many messages to this person in a short time. Wait a little.',
    132001: 'This template is not approved on the WhatsApp account that sends it.',
    133010: 'This number is not registered with the WhatsApp API yet.',
}


# ══════════════════════════════════════════════════════════════════════════
#  MIGRATION (additive)
# ══════════════════════════════════════════════════════════════════════════
@register_migration
def migrate(conn):
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS wa_accounts (
        company_id INTEGER PRIMARY KEY,
        waba_id TEXT DEFAULT '',
        name TEXT DEFAULT '',
        token TEXT DEFAULT '',                -- sealed (server.seal_secret), never sent to a browser
        connected_by INTEGER DEFAULT 0,
        connected_at TEXT DEFAULT '',
        last_event_at TEXT DEFAULT ''         -- last webhook call for this company
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS wa_numbers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL,
        phone_number_id TEXT NOT NULL,        -- Meta's id
        display_phone TEXT DEFAULT '',
        verified_name TEXT DEFAULT '',
        quality TEXT DEFAULT '',
        user_id INTEGER DEFAULT 0,            -- the caller who has this number
        active INTEGER DEFAULT 1,
        created_at TEXT DEFAULT ''
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS wa_templates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL,
        waba_id TEXT DEFAULT '',
        key TEXT NOT NULL,
        version INTEGER DEFAULT 1,
        name TEXT DEFAULT '',
        body TEXT DEFAULT '',
        status TEXT DEFAULT 'PENDING',        -- Meta's word: PENDING | APPROVED | REJECTED | PAUSED ...
        reason TEXT DEFAULT '',
        submitted_by INTEGER DEFAULT 0,
        submitted_at TEXT DEFAULT ''
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS wa_optout (
        company_id INTEGER NOT NULL,
        phone10 TEXT NOT NULL,
        source TEXT DEFAULT 'candidate',      -- candidate | staff | meta
        by_user INTEGER DEFAULT 0,
        created_at TEXT DEFAULT '',
        PRIMARY KEY (company_id, phone10)
    )''')

    def add(table, cols):
        have = {r[1] for r in c.execute(f'PRAGMA table_info({table})')}
        for col, d in cols:
            if have and col not in have:
                c.execute(f'ALTER TABLE {table} ADD COLUMN {col} {d}')
    add('wa_conversations', [('number_id', 'INTEGER DEFAULT 0'), ('phone10', "TEXT DEFAULT ''"), ('unread', 'INTEGER DEFAULT 0')])
    add('wa_messages', [('number_id', 'INTEGER DEFAULT 0'), ('status', "TEXT DEFAULT ''"), ('error', "TEXT DEFAULT ''"),
                        ('sent_by', 'INTEGER DEFAULT 0'), ('template_key', "TEXT DEFAULT ''"), ('media_id', "TEXT DEFAULT ''"),
                        ('media_name', "TEXT DEFAULT ''")])
    for sql in (
        'CREATE UNIQUE INDEX IF NOT EXISTS ux_wan_pid ON wa_numbers(phone_number_id) WHERE active=1',
        'CREATE UNIQUE INDEX IF NOT EXISTS ux_wan_user ON wa_numbers(user_id) WHERE active=1 AND user_id>0',
        'CREATE INDEX IF NOT EXISTS idx_wan_co ON wa_numbers(company_id, active)',
        'CREATE INDEX IF NOT EXISTS idx_wat_co ON wa_templates(company_id, key, version)',
        # one first message per chat, however often the button is pressed
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_wam_intro ON wa_messages(conversation_id) WHERE template_key='intro' AND status!='failed'",
        'CREATE INDEX IF NOT EXISTS idx_wam_wamid ON wa_messages(wa_message_id)',
        'CREATE INDEX IF NOT EXISTS idx_wam_num ON wa_messages(number_id, conversation_id)',
        'CREATE INDEX IF NOT EXISTS idx_wac_phone ON wa_conversations(company_id, phone10)',
    ):
        c.execute(sql)


# ══════════════════════════════════════════════════════════════════════════
#  Small helpers
# ══════════════════════════════════════════════════════════════════════════
class WaError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.code = code


def _err(e, code=400):
    return jsonify({'ok': False, 'error': str(e)}), getattr(e, 'code', code)


def _co():
    return int(effective_company_id() or 0)


def _uid():
    return int(real_user_id() or 0)


def _body():
    d = request.get_json(silent=True)
    return d if isinstance(d, dict) else {}


_int = cd._int


def wa_phone(raw):
    """Digits with country code, or '' when it cannot be a mobile number.
    A profile may hold two numbers ("98…, 97…"): the first one counts."""
    for part in re.split(r'[,/;|]|\bor\b', str(raw or '')):
        d = re.sub(r'\D', '', part).lstrip('0')
        if len(d) == 10 and d[0] in '6789':
            return '91' + d
        if 11 <= len(d) <= 15:
            return d
    return ''


def _p10(phone):
    return re.sub(r'\D', '', str(phone or ''))[-10:]


def opted_out(conn, co, phone):
    """'' or who stopped it. Used by every sender, the older WhatsApp code included."""
    r = conn.execute('SELECT source FROM wa_optout WHERE company_id=? AND phone10=?', (co, _p10(phone))).fetchone()
    return r['source'] if r else ''


def _stop(conn, co, phone, source, by=0):
    conn.execute('INSERT OR IGNORE INTO wa_optout (company_id, phone10, source, by_user, created_at) VALUES (?,?,?,?,?)',
                 (co, _p10(phone), source, by, ts()))


# ══════════════════════════════════════════════════════════════════════════
#  Meta
# ══════════════════════════════════════════════════════════════════════════
def graph(method, path, token, **kw):
    """(status, json). status 0 = no answer. Never raises, never logs the token."""
    import requests
    ver = (os.environ.get('WA_GRAPH_VERSION') or 'v25.0').strip()
    try:
        r = requests.request(method, f'https://graph.facebook.com/{ver}/{path}', timeout=15,
                             headers={'Authorization': 'Bearer ' + token}, **kw)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {}
    except requests.exceptions.RequestException as e:
        return 0, {'error': {'message': type(e).__name__}}


def _why(j):
    e = (j or {}).get('error') or {}
    code = _int(e.get('code'))
    return code, ERRORS.get(code) or str(e.get('error_user_msg') or e.get('message') or 'WhatsApp did not accept this.')[:300]


def _account(conn, co, need=True):
    r = conn.execute('SELECT * FROM wa_accounts WHERE company_id=?', (co,)).fetchone()
    tok = _core().unseal_secret(r['token']) if r and r['token'] else ''
    if not tok:
        if need:
            raise WaError('WhatsApp is not connected yet. An admin connects it under WhatsApp > Setup.', 409)
        return None
    return {'waba_id': r['waba_id'], 'token': tok, 'name': r['name']}


# ══════════════════════════════════════════════════════════════════════════
#  Who may see a chat
# ══════════════════════════════════════════════════════════════════════════
_FROM = ("FROM wa_conversations v LEFT JOIN candidates c ON c.id=v.candidate_id AND c.owner_id=v.company_id "
         "LEFT JOIN mandates m ON m.id=c.mandate_id LEFT JOIN call_mandate cm ON cm.mandate_id=c.mandate_id "
         "LEFT JOIN call_assign ca ON ca.candidate_id=c.id AND ca.mandate_id=c.mandate_id "
         "LEFT JOIN wa_numbers n ON n.id=v.number_id "
         "WHERE v.company_id=? AND COALESCE(v.status,'')!='failed_invalid_number' ")


def _mine():
    """Admins: all. Others: candidates they call now, positions they own, and unknown
    people who wrote to their number."""
    if is_company_admin():
        return '', []
    from modules.access import candidate_id_scope_sql
    scope, p = candidate_id_scope_sql('v.candidate_id')
    me = _uid()
    return (' AND ((c.id IS NOT NULL' + scope + ' AND (COALESCE(m.assigned_user_id,0)=? '
            'OR COALESCE(ca.caller_id, NULLIF(cm.caller_id,0), n.user_id, 0)=?)) OR (COALESCE(v.candidate_id,0)=0 AND n.user_id=?))',
            p + [me, me, me])


def _open(conn, d):
    """The chat named by {chat_id} or {candidate_id}, if the user may use it.
    -> (conversation row or None, candidate row or None)"""
    co, chat, cid = _co(), _int(d.get('chat_id')), _int(d.get('candidate_id'))
    if chat:
        sql, p = _mine()
        v = conn.execute('SELECT v.* ' + _FROM + 'AND v.id=?' + sql, [co, chat] + p).fetchone()
        if not v:
            raise WaError('Chat not found', 404)
        return v, (cd._candidate(conn, v['candidate_id'], co) if v['candidate_id'] else None)
    c = cd._candidate(conn, cid, co) if cid else None
    m = cd._mandate(conn, c['mandate_id'], co) if c else None
    if not c or not (is_company_admin() or (m and (m['owner_uid'] == _uid() or cd.caller_for(conn, co, cid, m['id']) == _uid()))):
        raise WaError('Chat not found', 404)
    return _chat_of(conn, co, cid), c


def _chat_of(conn, co, cid):
    return conn.execute('SELECT * FROM wa_conversations WHERE company_id=? AND candidate_id=? ORDER BY id DESC LIMIT 1', (co, cid)).fetchone()


def _new_chat(conn, co, cand, phone, number_id, name=''):
    now = ts()
    return conn.execute(
        'INSERT INTO wa_conversations (company_id,candidate_id,mandate_id,candidate_phone,candidate_name,status,auto_mode,'
        "number_id,phone10,last_message_at,created_at,updated_at) VALUES (?,?,?,?,?,'active',0,?,?,?,?,?)",
        (co, cand['id'] if cand else 0, cand['mandate_id'] if cand else 0, phone, (cand['name'] if cand else name) or '',
         number_id, _p10(phone), now, now, now)).lastrowid


# ══════════════════════════════════════════════════════════════════════════
#  Sending
# ══════════════════════════════════════════════════════════════════════════
def _sender(conn, co, conv, cand):
    """The number this chat goes out from: the one of the candidate's caller today."""
    if cand:
        caller = cd.caller_for(conn, co, cand['id'], cand['mandate_id'])
        if not caller:
            raise WaError('Pick a caller for this candidate first. The message goes from the caller’s number.')
        n = conn.execute('SELECT * FROM wa_numbers WHERE company_id=? AND user_id=? AND active=1', (co, caller)).fetchone()
        if not n:
            raise WaError(f"{cd._names(conn, [caller]).get(caller, 'The caller')} has no WhatsApp number yet. An admin can give one under Setup.")
        return n
    n = conn.execute('SELECT * FROM wa_numbers WHERE id=? AND company_id=? AND active=1', (conv['number_id'], co)).fetchone()
    if not n:
        raise WaError('This number is no longer connected.')
    return n


def _window_ends(conn, conv_id, number_id):
    """Free text is allowed for 24 hours after THEIR last message to THIS number."""
    r = conn.execute("SELECT MAX(created_at) AS t FROM wa_messages WHERE conversation_id=? AND number_id=? AND direction='inbound'",
                     (conv_id, number_id)).fetchone()
    if not r or not r['t']:
        return ''
    end = cd._iso(cd._dt(r['t']) + datetime.timedelta(hours=WINDOW_HOURS))
    return end if end > ts() else ''


def _deliver(conn, acc, num, conv_id, phone, payload, content, by=0, tkey='', kind='text'):
    """Write the row, send, record the answer. The row exists before the send, so a
    crash or a lost answer never hides a message that may have gone out."""
    import sqlite3
    now = ts()
    who = cd._names(conn, [by]).get(by, '') if by else 'System'
    try:
        mid = conn.execute(
            'INSERT INTO wa_messages (conversation_id,direction,sender,content,message_type,ai_action_taken,number_id,status,sent_by,'
            "template_key,created_at) VALUES (?,'outbound',?,?,?,?,?,'sending',?,?,?)",
            (conv_id, who, content, kind, 'manual' if by else 'system', num['id'], by, tkey, now)).lastrowid
    except sqlite3.IntegrityError:
        conn.rollback()
        raise WaError('The first message was already sent to this candidate.', 409)
    conn.execute('UPDATE wa_conversations SET number_id=?, phone10=?, last_message_at=?, updated_at=? WHERE id=?',
                 (num['id'], _p10(phone), now, now, conv_id))
    conn.commit()
    st, j = graph('POST', f"{num['phone_number_id']}/messages", acc['token'],
                  json=dict(payload, messaging_product='whatsapp', to=phone, biz_opaque_callback_data=str(mid)))
    wamid = str((((j or {}).get('messages') or [{}])[0] or {}).get('id') or '')
    if wamid:
        conn.execute("UPDATE wa_messages SET wa_message_id=?, delivered=1, status=CASE WHEN status IN ('sending','unsure') THEN 'sent' "
                     'ELSE status END WHERE id=?', (wamid, mid))
        conn.commit()
        return mid, '', now
    if not st or st >= 500:
        msg = 'WhatsApp did not answer. The message may or may not have gone. Its status will update here.'
        conn.execute("UPDATE wa_messages SET status='unsure', error=? WHERE id=? AND status='sending'", (msg, mid))
        conn.commit()
        return mid, msg, now
    code, msg = _why(j)
    if code == 131050:
        _stop(conn, num['company_id'], phone, 'meta')
    conn.execute("UPDATE wa_messages SET status='failed', error=? WHERE id=?", (msg, mid))
    conn.commit()
    return mid, msg, now


def _fields(text):
    return list(dict.fromkeys(re.findall(r'\{(\w+)\}', text)))


def _numbered(text):
    """'Hi {name}' -> 'Hi {{1}}', as Meta wants it."""
    order = _fields(text)
    return re.sub(r'\{(\w+)\}', lambda k: '{{%d}}' % (order.index(k.group(1)) + 1), text)


def _live_template(conn, co, key):
    return conn.execute("SELECT t.* FROM wa_templates t JOIN wa_accounts a ON a.company_id=t.company_id AND a.waba_id=t.waba_id "
                        "WHERE t.company_id=? AND t.key=? AND t.status='APPROVED' ORDER BY t.version DESC LIMIT 1", (co, key)).fetchone()


def _company_name(conn, co):
    r = conn.execute("SELECT value FROM tenant_settings WHERE company_id=? AND key='company_name'", (co,)).fetchone()
    if r and (r['value'] or '').strip():
        return r['value'].strip()
    r = conn.execute('SELECT name FROM companies WHERE id=?', (co,)).fetchone()
    return (r['name'] if r else '') or 'our recruitment team'


def _last_other_caller(conn, conv_id, num):
    """Who wrote to them before, when it was from another number."""
    if not conv_id:
        return ''
    r = conn.execute("SELECT x.number_id, n.user_id FROM wa_messages x JOIN wa_numbers n ON n.id=x.number_id WHERE x.conversation_id=? "
                     "AND x.direction='outbound' AND COALESCE(x.status,'')!='failed' ORDER BY x.id DESC LIMIT 1", (conv_id,)).fetchone()
    if not r or r['number_id'] == num['id']:
        return ''
    return cd._names(conn, [r['user_id']]).get(_int(r['user_id']), '') or 'my colleague'


def _next_template(conn, conv, num):
    """Which template fits now: first message, a new caller, or picking up again."""
    cid = conv['id'] if conv else 0
    had = conn.execute("SELECT 1 FROM wa_messages WHERE conversation_id=? AND number_id>0 AND (direction='inbound' OR "
                       "COALESCE(status,'')!='failed') LIMIT 1", (cid,)).fetchone()
    if not had:
        return 'intro'
    return 'new_caller' if _last_other_caller(conn, cid, num) else 'follow_up'


def _state(conn, co, conv, cand):
    """What can be sent in this chat right now, and why not."""
    out = {'can_text': False, 'template': '', 'preview': '', 'reason': '', 'from': '', 'window_ends': '', 'stopped': ''}
    phone = wa_phone(cand['phone']) if cand else (conv['candidate_phone'] if conv else '')
    out['stopped'] = opted_out(conn, co, phone) if phone else ''
    try:
        if not phone:
            raise WaError('There is no usable mobile number on this profile.')
        _account(conn, co)
        num = _sender(conn, co, conv, cand)
        out['from'] = f"{num['display_phone']}" + (f" ({cd._names(conn, [num['user_id']]).get(num['user_id'], '')})" if num['user_id'] else '')
        if out['stopped']:
            raise WaError('They asked us to stop. Nothing can be sent.' if out['stopped'] == 'candidate' else 'Messages to this person are stopped.')
        end = _window_ends(conn, conv['id'], num['id']) if conv else ''
        if end:
            out.update(can_text=True, window_ends=end)
        elif not cand:
            raise WaError('More than 24 hours since their last message. Add them as a candidate to write first.')
        else:
            key = _next_template(conn, conv, num)
            t = _live_template(conn, co, key)
            if not t:
                raise WaError(f'“{TEMPLATES[key]["label"]}” is not approved by Meta yet. An admin can check it under Setup.')
            out.update(template=key, preview=_fill(conn, co, t['body'], conv, cand, num)[0])
    except WaError as e:
        out['reason'] = str(e)
    return out


def _fill(conn, co, body, conv, cand, num):
    m = conn.execute('SELECT role, location FROM mandates WHERE id=? AND owner_id=?', (cand['mandate_id'], co)).fetchone()
    v = {'name': (cand['name'] or '').split(' ')[0], 'recruiter': cd._names(conn, [num['user_id']]).get(num['user_id'], ''),
         'company': _company_name(conn, co), 'role': m['role'] if m else '', 'location': m['location'] if m else '',
         'old_recruiter': _last_other_caller(conn, conv['id'] if conv else 0, num)}
    blank = {'name': 'there', 'recruiter': 'the recruiter', 'role': 'open', 'location': 'to be discussed', 'old_recruiter': 'my colleague'}
    v = {k: (re.sub(r'\s+', ' ', str(x or '')).strip() or blank.get(k, '-'))[:200] for k, x in v.items()}
    return re.sub(r'\{(\w+)\}', lambda k: v.get(k.group(1), ''), body), [v.get(f, '-') for f in _fields(body)]


@bp.route('/send', methods=['POST'])
@login_required
def send():
    """{chat_id | candidate_id, text} or {…, template}. Free text only inside 24 hours."""
    d, co, me = _body(), _co(), _uid()
    text, key = str(d.get('text') or '').strip(), str(d.get('template') or '')
    conn = get_db()
    try:
        conv, cand = _open(conn, d)
        acc = _account(conn, co)
        s = _state(conn, co, conv, cand)
        if s['reason']:
            raise WaError(s['reason'], 409)
        num = _sender(conn, co, conv, cand)
        phone = wa_phone(cand['phone']) if cand else conv['candidate_phone']
        if key:
            if key != s['template']:
                raise WaError('This chat has moved on. Reload it and try again.', 409)
            t = _live_template(conn, co, key)
            content, params = _fill(conn, co, t['body'], conv, cand, num)
            payload = {'type': 'template', 'template': {'name': t['name'], 'language': {'code': 'en'}, 'components': [
                {'type': 'body', 'parameters': [{'type': 'text', 'text': x} for x in params]}]}}
        else:
            if not text:
                raise WaError('Write a message first.')
            if len(text) > 4000:
                raise WaError('The message is too long (4,000 letters at most).')
            if not s['can_text']:
                raise WaError(ERRORS[131047], 409)
            content, payload = text, {'type': 'text', 'text': {'body': text, 'preview_url': False}}
        conv_id = conv['id'] if conv else _new_chat(conn, co, cand, phone, num['id'])
        mid, problem, at = _deliver(conn, acc, num, conv_id, phone, payload, content, me, key, 'template' if key else 'text')
        status = conn.execute('SELECT status FROM wa_messages WHERE id=?', (mid,)).fetchone()['status']
        if key == 'intro' and cand and status != 'failed':
            conn.execute("UPDATE candidates SET msg1_sent_at=? WHERE id=? AND COALESCE(msg1_sent_at,'')=''", (at, cand['id']))
            conn.commit()
    except WaError as e:
        return _err(e)
    finally:
        conn.close()
    log_activity('wa_desk.send', f"WhatsApp to {cand['name'] if cand else phone}: {TEMPLATES[key]['label'] if key else 'message'}",
                 entity_type='candidate', entity_id=cand['id'] if cand else 0)
    if status == 'failed':
        return jsonify({'ok': False, 'error': problem, 'chat_id': conv_id}), 502
    return jsonify({'ok': True, 'chat_id': conv_id, 'status': status, 'warning': problem})


# ══════════════════════════════════════════════════════════════════════════
#  Receiving (called by the signed webhook)
# ══════════════════════════════════════════════════════════════════════════
def handle_value(value):
    """One `value` of a webhook call. True when the number is ours to handle.
    Raises on a database error, so Meta sends it again; repeats are ignored."""
    pid = str((value.get('metadata') or {}).get('phone_number_id') or '')
    if not pid:
        return False
    conn = get_db()
    try:
        num = conn.execute('SELECT * FROM wa_numbers WHERE phone_number_id=? AND active=1', (pid,)).fetchone()
        if not num:
            return False
        conn.execute('UPDATE wa_accounts SET last_event_at=? WHERE company_id=?', (ts(), num['company_id']))
        conn.commit()
        names = {str(x.get('wa_id') or ''): str((x.get('profile') or {}).get('name') or '') for x in value.get('contacts') or []}
        for m in value.get('messages') or []:
            _incoming(conn, num, m, names.get(str(m.get('from') or ''), ''))
        for s in value.get('statuses') or []:
            _status(conn, num, s)
        return True
    finally:
        conn.close()


def _when(stamp):
    now = ts()
    try:
        t = cd._iso(datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=int(stamp), hours=5, minutes=30))
        return min(t, now)
    except (TypeError, ValueError, OverflowError):
        return now


def _read(m):
    """(text, kind, media id, file name) of an incoming message."""
    kind = str(m.get('type') or '')
    part = m.get(kind) if isinstance(m.get(kind), dict) else {}
    if kind == 'text':
        return str(part.get('body') or ''), 'text', '', ''
    if kind == 'button':
        return str(part.get('text') or ''), 'text', '', ''
    if kind == 'interactive':
        r = part.get('button_reply') or part.get('list_reply') or {}
        return str(r.get('title') or ''), 'text', '', ''
    label = f"[{KINDS.get(kind, 'Message of a kind the ATS cannot show')}]"
    cap = str(part.get('caption') or '')
    return (label + (' ' + cap if cap else '')), kind or 'unknown', str(part.get('id') or ''), str(part.get('filename') or '')[:200]


def _find_chat(conn, num, phone, name):
    """The chat an incoming message belongs to. Prefers the one this number already has."""
    co, p10 = num['company_id'], _p10(phone)
    v = conn.execute('SELECT v.* FROM wa_messages x JOIN wa_conversations v ON v.id=x.conversation_id WHERE x.number_id=? AND v.company_id=? '
                     'AND v.phone10=? ORDER BY x.id DESC LIMIT 1', (num['id'], co, p10)).fetchone()
    if v and v['candidate_id'] and cd._candidate(conn, v['candidate_id'], co):
        return v['id']
    same = _core()._find_same_person(conn, co, phone, '')
    if same:
        act = {r['id'] for r in conn.execute("SELECT id FROM mandates WHERE owner_id=? AND COALESCE(NULLIF(status,''),'active')='active'", (co,))}
        best = max(same, key=lambda s: (s['mandate_id'] in act, s['id']))
        cand = cd._candidate(conn, best['id'], co)
        old = _chat_of(conn, co, cand['id'])
        if v and not old:                              # was unknown until now: the chat joins the profile
            conn.execute('UPDATE wa_conversations SET candidate_id=?, mandate_id=?, candidate_name=? WHERE id=?',
                         (cand['id'], cand['mandate_id'], cand['name'] or '', v['id']))
            return v['id']
        return old['id'] if old else _new_chat(conn, co, cand, phone, num['id'])
    return v['id'] if v else _new_chat(conn, co, None, phone, num['id'], name[:120])


def _watchers(conn, co, conv, num):
    """Who is told about a reply: the caller of today, else the number's holder, else the owner / admins."""
    if conv['candidate_id']:
        c = cd._candidate(conn, conv['candidate_id'], co)
        m = cd._mandate(conn, c['mandate_id'], co) if c else None
        u = cd.caller_for(conn, co, c['id'], m['id']) if m else 0
        if u or num['user_id'] or (m and m['owner_uid']):
            return [u or num['user_id'] or m['owner_uid']], (m['id'] if m else 0)
    return ([num['user_id']] if num['user_id'] else cd._admins(conn, co)), 0


def _incoming(conn, num, m, name):
    kind, phone, wamid = str(m.get('type') or ''), wa_phone(m.get('from')), str(m.get('id') or '')
    if not phone or not wamid or kind in ('reaction', 'system', 'errors'):
        return
    co = num['company_id']
    text, mtype, media, fname = _read(m)
    conn.execute('BEGIN IMMEDIATE')                    # Meta repeats calls, also at the same moment
    if conn.execute('SELECT 1 FROM wa_messages WHERE wa_message_id=? AND number_id=? LIMIT 1', (wamid, num['id'])).fetchone():
        conn.rollback()
        return
    at, conv_id = _when(m.get('timestamp')), _find_chat(conn, num, phone, name)
    conv = conn.execute('SELECT * FROM wa_conversations WHERE id=?', (conv_id,)).fetchone()
    who = conv['candidate_name'] or name or phone
    conn.execute('INSERT INTO wa_messages (conversation_id,direction,sender,content,message_type,wa_message_id,number_id,status,media_id,'
                 "media_name,created_at) VALUES (?,'inbound',?,?,?,?,?,'received',?,?,?)",
                 (conv_id, who, text[:8000], mtype, wamid, num['id'], media, fname, at))
    conn.execute("UPDATE wa_conversations SET unread=COALESCE(unread,0)+1, number_id=?, phone10=?, status='active', last_message_at=?, "
                 'updated_at=? WHERE id=?', (num['id'], _p10(phone), at, ts(), conv_id))
    word = re.sub(r"[^\w ]", '', text.lower().replace("'", '')).strip()
    stopped = opted_out(conn, co, phone)
    note = ''
    if word in STOP_WORDS and stopped != 'candidate':
        conn.execute("INSERT OR REPLACE INTO wa_optout (company_id, phone10, source, by_user, created_at) VALUES (?,?,'candidate',0,?)",
                     (co, _p10(phone), ts()))
        note = 'You will not get more messages from us. If you change your mind, reply START.'
    elif word in START_WORDS and stopped == 'candidate':
        conn.execute('DELETE FROM wa_optout WHERE company_id=? AND phone10=?', (co, _p10(phone)))
        note = 'You will get messages from us again.'
    uids, mid = _watchers(conn, co, conv, num)
    if note or not _int(conv['unread']):               # one bell per unread chat, not one per line
        cd._notify(conn, co, uids, 'wa_stop' if word in STOP_WORDS else 'wa_reply',
                   f'{who} asked to stop messages' if word in STOP_WORDS else f'{who} replied on WhatsApp', [text[:160]],
                   conv['candidate_id'], mid)
    conn.commit()
    if note:
        acc = _account(conn, co, need=False)
        if acc:
            _deliver(conn, acc, num, conv_id, phone, {'type': 'text', 'text': {'body': note}}, note)


def _status(conn, num, s):
    new, wamid = str(s.get('status') or ''), str(s.get('id') or '')
    if new not in RANK and new != 'failed':
        return
    # our own row number travels with the message, for a status that beats our own save
    row = conn.execute('SELECT x.*, v.phone10, v.candidate_id FROM wa_messages x JOIN wa_conversations v ON v.id=x.conversation_id '
                       "WHERE x.number_id=? AND x.direction='outbound' AND (x.wa_message_id=? OR (x.wa_message_id='' AND x.id=?)) LIMIT 1",
                       (num['id'], wamid, _int(s.get('biz_opaque_callback_data')))).fetchone()
    if not row or row['status'] == 'failed':
        return
    if new == 'failed':
        code, msg = _why({'error': (s.get('errors') or [{}])[0]})
        if code == 131050:
            _stop(conn, num['company_id'], row['phone10'], 'meta')
        conn.execute("UPDATE wa_messages SET status='failed', error=?, delivered=0, wa_message_id=? WHERE id=?", (msg, wamid, row['id']))
        if row['template_key'] == 'intro':             # nobody was reached, so it does not count as contact
            conn.execute("UPDATE candidates SET msg1_sent_at='' WHERE id=? AND msg1_sent_at=?", (row['candidate_id'], row['created_at']))
        cd._notify(conn, num['company_id'], [row['sent_by'] or num['user_id']], 'wa_failed', 'WhatsApp message not delivered', [msg],
                   row['candidate_id'])
    elif RANK[new] > RANK.get(row['status'], 0):
        conn.execute("UPDATE wa_messages SET status=?, error='', delivered=1, wa_message_id=?, read_at=CASE WHEN ?='read' THEN ? ELSE read_at END "
                     'WHERE id=?', (new, wamid, new, _when(s.get('timestamp')), row['id']))
    conn.commit()


# ══════════════════════════════════════════════════════════════════════════
#  Inbox
# ══════════════════════════════════════════════════════════════════════════
@bp.route('/chats', methods=['GET'])
@login_required
def chats():
    """WhatsApp chats of the candidates this user calls (owners: their positions, admins: all). ?q= ?unread=1"""
    co, q = _co(), (request.args.get('q') or '').strip()
    sql, p = _mine()
    if q:
        sql += ' AND (v.candidate_name LIKE ? OR c.name LIKE ? OR v.candidate_phone LIKE ? OR m.role LIKE ?)'
        p = p + ['%' + q + '%'] * 4
    if request.args.get('unread'):
        sql += ' AND COALESCE(v.unread,0)>0'
    conn = get_db()
    try:
        rows = conn.execute(
            'SELECT v.id, v.candidate_id, COALESCE(NULLIF(c.name,\'\'), v.candidate_name) AS name, v.candidate_phone AS phone, v.unread, '
            'v.last_message_at, m.role, m.client, COALESCE(ca.caller_id, NULLIF(cm.caller_id,0), n.user_id, 0) AS caller_id, '
            '(SELECT x.id FROM wa_messages x WHERE x.conversation_id=v.id ORDER BY x.id DESC LIMIT 1) AS last_id '
            + _FROM + sql + ' ORDER BY v.last_message_at DESC, v.id DESC LIMIT 200', [co] + p).fetchall()
        ids = [r['last_id'] for r in rows if r['last_id']]
        last = {r['id']: r for r in conn.execute(f'SELECT id, content, direction, status FROM wa_messages WHERE id IN ({cd._marks(ids)})', ids)} if ids else {}
        names = cd._names(conn, [r['caller_id'] for r in rows])
        out = []
        for r in rows:
            x = last.get(r['last_id'])
            out.append({'id': r['id'], 'candidate_id': r['candidate_id'], 'name': r['name'] or r['phone'], 'phone': r['phone'],
                        'role': r['role'] or '', 'client': r['client'] or '', 'caller': names.get(_int(r['caller_id']), ''),
                        'unread': _int(r['unread']), 'at': r['last_message_at'], 'last': (x['content'] or '')[:140] if x else '',
                        'last_out': bool(x and x['direction'] == 'outbound'), 'last_status': (x['status'] or '') if x else ''})
        return jsonify({'ok': True, 'now': ts(), 'chats': out, 'is_admin': bool(is_company_admin()),
                        'connected': bool(_account(conn, co, need=False))})
    finally:
        conn.close()


@bp.route('/chat', methods=['GET'])
@login_required
def chat():
    """One WhatsApp chat with every message. ?chat_id= or ?candidate_id="""
    co = _co()
    conn = get_db()
    try:
        v, c = _open(conn, request.args)
        msgs = conn.execute('SELECT * FROM (SELECT * FROM wa_messages WHERE conversation_id=? ORDER BY id DESC LIMIT 500) ORDER BY created_at, id',
                            (v['id'] if v else 0,)).fetchall()
        m = cd._mandate(conn, c['mandate_id'], co) if c else None
        caller = cd.caller_for(conn, co, c['id'], m['id']) if m else 0
        nums = {r['id']: r for r in conn.execute('SELECT id, display_phone, user_id FROM wa_numbers WHERE company_id=?', (co,))}
        names = cd._names(conn, [caller])
        return jsonify({
            'ok': True, 'now': ts(), 'chat_id': v['id'] if v else 0, 'candidate_id': c['id'] if c else 0,
            'name': (c['name'] if c else (v['candidate_name'] or v['candidate_phone'])), 'phone': (c['phone'] if c else v['candidate_phone']) or '',
            'stage': (c['stage'] or '') if c else '', 'role': m['role'] if m else '', 'client': m['client'] if m else '',
            'caller': names.get(caller, ''), 'state': _state(conn, co, v, c), 'is_admin': bool(is_company_admin()),
            'messages': [{'id': x['id'], 'out': x['direction'] == 'outbound', 'sender': x['sender'] or '', 'text': x['content'] or '',
                          'at': x['created_at'], 'status': x['status'] or '', 'error': x['error'] or '', 'kind': x['message_type'] or 'text',
                          'media': bool(x['media_id']), 'file': x['media_name'] or '',
                          'number': nums[x['number_id']]['display_phone'] if x['number_id'] in nums else ''} for x in msgs]})
    except WaError as e:
        return _err(e)
    finally:
        conn.close()


@bp.route('/seen', methods=['POST'])
@login_required
def seen():
    """{chat_id}. Clears unread, but only when the person who has to answer opened it."""
    conn = get_db()
    try:
        v, c = _open(conn, _body())
        num = conn.execute('SELECT * FROM wa_numbers WHERE id=?', (v['number_id'] if v else 0,)).fetchone()
        done = bool(v and num and _uid() in _watchers(conn, _co(), v, num)[0])
        if done:
            conn.execute('UPDATE wa_conversations SET unread=0 WHERE id=?', (v['id'],))
            conn.commit()
        return jsonify({'ok': True, 'cleared': done})
    except WaError as e:
        return _err(e)
    finally:
        conn.close()


@bp.route('/stop', methods=['POST'])
@login_required
def stop():
    """{chat_id|candidate_id, on}. Staff can stop messages; only an admin can lift a stop
    set by staff, and nobody can lift one the candidate asked for (they reply START)."""
    d, co = _body(), _co()
    conn = get_db()
    try:
        v, c = _open(conn, d)
        phone = wa_phone(c['phone']) if c else v['candidate_phone']
        if not phone:
            raise WaError('There is no usable mobile number on this profile.')
        if d.get('on', True):
            _stop(conn, co, phone, 'staff', _uid())
        else:
            if not is_company_admin() or opted_out(conn, co, phone) != 'staff':
                raise WaError('Only an admin can lift this, and only when staff set it.', 403)
            conn.execute('DELETE FROM wa_optout WHERE company_id=? AND phone10=?', (co, _p10(phone)))
        conn.commit()
        return jsonify({'ok': True})
    except WaError as e:
        return _err(e)
    finally:
        conn.close()


@bp.route('/media', methods=['GET'])
@login_required
def media():
    """?chat_id=&message_id= : a file the candidate sent, fetched from Meta (kept there about 30 days)."""
    import requests
    from urllib.parse import urlparse
    conn = get_db()
    try:
        v, _ = _open(conn, {'chat_id': request.args.get('chat_id')})
        x = conn.execute("SELECT * FROM wa_messages WHERE id=? AND conversation_id=? AND media_id!=''", (_int(request.args.get('message_id')), v['id'])).fetchone()
        if not x:
            raise WaError('File not found', 404)
        acc = _account(conn, _co())
    except WaError as e:
        return _err(e)
    finally:
        conn.close()
    st, j = graph('GET', x['media_id'], acc['token'])
    url = str((j or {}).get('url') or '')
    host = (urlparse(url).hostname or '').lower()
    if st != 200 or not url.startswith('https://') or not host.endswith(('.fbsbx.com', '.facebook.com', '.fbcdn.net', '.whatsapp.net')):
        return _err('WhatsApp no longer has this file. Ask them to send it again.', 404)
    try:
        r = requests.get(url, headers={'Authorization': 'Bearer ' + acc['token']}, timeout=30, stream=True)
        data = r.raw.read(26 * 1024 * 1024, decode_content=True) if r.status_code == 200 else b''
    except Exception:
        data = b''
    if not data or len(data) > 25 * 1024 * 1024:
        return _err('Could not fetch this file from WhatsApp.', 502)
    ext = {'image/jpeg': '.jpg', 'image/png': '.png', 'image/webp': '.webp', 'audio/ogg': '.ogg', 'audio/mpeg': '.mp3', 'audio/mp4': '.m4a',
           'video/mp4': '.mp4', 'application/pdf': '.pdf'}.get(str(j.get('mime_type') or '').split(';')[0], '.bin')
    name = re.sub(r'[^\w. -]', '_', x['media_name'] or '') or f"whatsapp-{x['id']}{ext}"
    # always a download: a stranger's file never runs as a page of the ATS
    return Response(data, mimetype='application/octet-stream', headers={
        'Content-Disposition': f'attachment; filename="{name}"', 'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, no-store'})


@bp.route('/count', methods=['GET'])
@login_required
def count():
    """Unread WhatsApp chats waiting for this user."""
    conn = get_db()
    try:
        me = _uid()
        sql, p = _mine()
        if is_company_admin():                         # an admin's badge counts their own chats, not the whole team's
            sql, p = ' AND COALESCE(ca.caller_id, NULLIF(cm.caller_id,0), n.user_id, 0)=?', [me]
        n = conn.execute('SELECT COUNT(*) AS n ' + _FROM + 'AND COALESCE(v.unread,0)>0' + sql, [_co()] + p).fetchone()['n']
        return jsonify({'ok': True, 'unread': n})
    finally:
        conn.close()


# ══════════════════════════════════════════════════════════════════════════
#  Setup (admins)
# ══════════════════════════════════════════════════════════════════════════
def _admin():
    if not is_company_admin():
        raise WaError('Only an admin can change the WhatsApp setup.', 403)


def _pull(conn, co, acc):
    """Numbers and template states as Meta has them now."""
    st, j = graph('GET', f"{acc['waba_id']}/phone_numbers", acc['token'],
                  params={'fields': 'id,display_phone_number,verified_name,quality_rating', 'limit': 100})
    if st != 200:
        raise WaError(_why(j)[1], 502)
    seen_ids = []
    for n in j.get('data') or []:
        pid = str(n.get('id') or '')
        if not pid:
            continue
        r = conn.execute('SELECT id, company_id FROM wa_numbers WHERE phone_number_id=? AND active=1', (pid,)).fetchone()
        if r and r['company_id'] != co:
            raise WaError(f"{n.get('display_phone_number')} is already connected to another workspace. Disconnect it there first.", 409)
        vals = (str(n.get('display_phone_number') or ''), str(n.get('verified_name') or ''), str(n.get('quality_rating') or ''))
        old = r or conn.execute('SELECT id FROM wa_numbers WHERE phone_number_id=? AND company_id=? ORDER BY id DESC LIMIT 1', (pid, co)).fetchone()
        if old:
            conn.execute('UPDATE wa_numbers SET display_phone=?, verified_name=?, quality=?, active=1 WHERE id=?', vals + (old['id'],))
        else:
            conn.execute('INSERT INTO wa_numbers (company_id, phone_number_id, display_phone, verified_name, quality, active, created_at) '
                         'VALUES (?,?,?,?,?,1,?)', (co, pid) + vals + (ts(),))
        seen_ids.append(pid)
    for r in conn.execute('SELECT id, phone_number_id FROM wa_numbers WHERE company_id=? AND active=1', (co,)).fetchall():
        if r['phone_number_id'] not in seen_ids:       # taken off the account at Meta
            conn.execute('UPDATE wa_numbers SET active=0, user_id=0 WHERE id=?', (r['id'],))
    st, j = graph('GET', f"{acc['waba_id']}/message_templates", acc['token'], params={'fields': 'name,status,rejected_reason', 'limit': 200})
    if st == 200:
        for t in j.get('data') or []:
            why = str(t.get('rejected_reason') or '')
            conn.execute('UPDATE wa_templates SET status=?, reason=? WHERE company_id=? AND waba_id=? AND name=?',
                         (str(t.get('status') or 'PENDING').upper(), '' if why.upper() == 'NONE' else why[:300], co, acc['waba_id'], t.get('name')))
    conn.commit()


def _setup_view(conn, co):
    a = conn.execute('SELECT * FROM wa_accounts WHERE company_id=?', (co,)).fetchone()
    base = (os.environ.get('PUBLIC_BASE_URL') or request.host_url).rstrip('/')
    vt = (os.environ.get('WA_VERIFY_TOKEN') or '').strip()
    tpl = []
    for k, t in TEMPLATES.items():
        rows = conn.execute('SELECT * FROM wa_templates WHERE company_id=? AND waba_id=? AND key=? ORDER BY version DESC',
                            (co, a['waba_id'] if a else '', k)).fetchall()
        r = rows[0] if rows else None
        tpl.append({'key': k, 'label': t['label'], 'body': r['body'] if r else t['body'], 'buttons': t['buttons'], 'status': r['status'] if r else '',
                    'reason': r['reason'] if r else '', 'in_use': any(x['status'] == 'APPROVED' for x in rows)})
    return {'ok': True, 'account': {'waba_id': a['waba_id'], 'name': a['name'], 'connected': bool(a['token']), 'at': cd._nice(a['connected_at']),
                                    'last_event': cd._nice(a['last_event_at']) if a['last_event_at'] else ''} if a else None,
            'webhook': {'url': base + '/api/wa/webhook', 'secret_set': bool((os.environ.get('META_APP_SECRET') or '').strip()),
                        'verify_set': bool(vt and vt != 'hirelab_wa_verify')},
            'numbers': [dict(r) for r in conn.execute('SELECT id, display_phone, verified_name, quality, user_id FROM wa_numbers WHERE company_id=? '
                                                      'AND active=1 ORDER BY id', (co,))],
            'team': list(cd._team(conn, co).values()), 'templates': tpl, 'fields': list(FIELDS)}


def _admin_route(work):
    """Run an admin action and answer with the fresh setup page data."""
    conn = get_db()
    try:
        _admin()
        work(conn, _co())
        return jsonify(_setup_view(conn, _co()))
    except WaError as e:
        conn.rollback()
        return _err(e)
    finally:
        conn.close()


@bp.route('/setup', methods=['GET'])
@login_required
def setup():
    return _admin_route(lambda conn, co: None)


@bp.route('/refresh', methods=['POST'])
@login_required
def refresh():
    return _admin_route(lambda conn, co: _pull(conn, co, _account(conn, co)))


@bp.route('/account', methods=['POST'])
@login_required
def connect():
    """{waba_id, token}. Checked with Meta before anything is saved."""
    d = _body()
    waba, token = re.sub(r'\s', '', str(d.get('waba_id') or '')), str(d.get('token') or '').strip()

    def work(conn, co):
        if not re.fullmatch(r'\d{5,25}', waba):
            raise WaError('The WhatsApp Business Account ID is a long number. Copy it from Meta > WhatsApp > API Setup.')
        if len(token) < 20 or re.search(r'\s', token):
            raise WaError('Paste the full access token.')
        st, j = graph('GET', waba, token, params={'fields': 'id,name'})
        if st != 200 or str(j.get('id')) != waba:
            raise WaError('Meta did not accept these. ' + _why(j)[1], 400)
        conn.execute('INSERT INTO wa_accounts (company_id, waba_id, name, token, connected_by, connected_at) VALUES (?,?,?,?,?,?) '
                     'ON CONFLICT(company_id) DO UPDATE SET waba_id=excluded.waba_id, name=excluded.name, token=excluded.token, '
                     'connected_by=excluded.connected_by, connected_at=excluded.connected_at',
                     (co, waba, str(j.get('name') or '')[:200], _core().seal_secret(token), _uid(), ts()))
        _pull(conn, co, {'waba_id': waba, 'token': token})          # commits, or raises and nothing is kept
        st, j = graph('POST', f'{waba}/subscribed_apps', token)      # so this account's messages reach our webhook
        if st != 200:
            raise WaError('Connected, but Meta refused to send replies here: ' + _why(j)[1], 502)
        log_activity('wa_desk.connect', f'WhatsApp account {waba} connected')
    return _admin_route(work)


@bp.route('/account', methods=['DELETE'])
@login_required
def disconnect():
    """Forget the token and free the numbers. Chats stay."""
    def work(conn, co):
        conn.execute("UPDATE wa_accounts SET token='' WHERE company_id=?", (co,))
        conn.execute('UPDATE wa_numbers SET active=0, user_id=0 WHERE company_id=?', (co,))
        conn.commit()
        log_activity('wa_desk.disconnect', 'WhatsApp account disconnected')
    return _admin_route(work)


@bp.route('/numbers/<int:nid>', methods=['PUT'])
@login_required
def give_number(nid):
    """{user_id}: the caller who has this number. 0 = nobody."""
    uid = _int(_body().get('user_id'))

    def work(conn, co):
        n = conn.execute('SELECT * FROM wa_numbers WHERE id=? AND company_id=? AND active=1', (nid, co)).fetchone()
        if not n:
            raise WaError('Number not found', 404)
        if uid and uid not in cd._team(conn, co):
            raise WaError('Pick an active member of your company.')
        other = conn.execute('SELECT display_phone FROM wa_numbers WHERE user_id=? AND active=1 AND id!=?', (uid, nid)).fetchone() if uid else None
        if other:
            raise WaError(f"This person already has {other['display_phone']}. Free that number first.", 409)
        conn.execute('UPDATE wa_numbers SET user_id=? WHERE id=?', (uid, nid))
        conn.commit()
        log_activity('wa_desk.number', f"{n['display_phone']} given to {cd._names(conn, [uid]).get(uid, 'nobody')}")
    return _admin_route(work)


@bp.route('/numbers/<int:nid>/test', methods=['POST'])
@login_required
def test_number(nid):
    """{phone}: Meta's ready-made "hello_world" message, to see that sending works."""
    phone = wa_phone(_body().get('phone'))

    def work(conn, co):
        n = conn.execute('SELECT * FROM wa_numbers WHERE id=? AND company_id=? AND active=1', (nid, co)).fetchone()
        if not n:
            raise WaError('Number not found', 404)
        if not phone:
            raise WaError('Enter a mobile number.')
        if opted_out(conn, co, phone):
            raise WaError('This person asked us to stop.', 409)
        st, j = graph('POST', f"{n['phone_number_id']}/messages", _account(conn, co)['token'], json={
            'messaging_product': 'whatsapp', 'to': phone, 'type': 'template', 'template': {'name': 'hello_world', 'language': {'code': 'en_US'}}})
        if not (j or {}).get('messages'):
            raise WaError(_why(j)[1], 502)
    return _admin_route(work)


@bp.route('/templates', methods=['POST'])
@login_required
def submit_template():
    """{key, body}: send a template to Meta for approval. The approved one stays in use meanwhile."""
    d = _body()
    key, body = str(d.get('key') or ''), str(d.get('body') or '').replace('\r', '').strip()

    def work(conn, co):
        t = TEMPLATES.get(key)
        if not t:
            raise WaError('Unknown template')
        used = _fields(body)
        if not 20 <= len(body) <= 1000:
            raise WaError('The text must be 20 to 1,000 letters.')
        if '{{' in body or re.sub(r'\{\w+\}', '', body).count('{') or [f for f in used if f not in FIELDS]:
            raise WaError('Use only these fields: ' + ', '.join('{%s}' % f for f in FIELDS))
        if [f for f in t['needs'] if f not in used]:
            raise WaError('Keep these fields: ' + ', '.join('{%s}' % f for f in t['needs']))
        if 'STOP' not in body:
            raise WaError('Keep the line that tells people they can reply STOP.')
        if re.search(r'^\{|\}$|\}\s*\{', body):
            raise WaError('Meta does not allow a field at the very start or end, or two fields side by side.')
        acc = _account(conn, co)
        last = conn.execute('SELECT * FROM wa_templates WHERE company_id=? AND waba_id=? AND key=? ORDER BY version DESC LIMIT 1',
                            (co, acc['waba_id'], key)).fetchone()
        if last and last['body'] == body and last['status'] in ('PENDING', 'APPROVED'):
            raise WaError('This text is already ' + ('approved.' if last['status'] == 'APPROVED' else 'with Meta for approval.'), 409)
        ver = (last['version'] if last else 0) + 1
        name = f"{t['name']}_v{ver}"
        comp = [{'type': 'BODY', 'text': _numbered(body), 'example': {'body_text': [[FIELDS[f] for f in used]]}}]
        if t['buttons']:
            comp.append({'type': 'BUTTONS', 'buttons': [{'type': 'QUICK_REPLY', 'text': b} for b in t['buttons']]})
        st, j = graph('POST', f"{acc['waba_id']}/message_templates", acc['token'],
                      json={'name': name, 'language': 'en', 'category': t['category'], 'components': comp})
        if st not in (200, 201) or not (j or {}).get('id'):
            raise WaError('Meta did not take this template: ' + _why(j)[1], 502)
        conn.execute('INSERT INTO wa_templates (company_id, waba_id, key, version, name, body, status, submitted_by, submitted_at) '
                     'VALUES (?,?,?,?,?,?,?,?,?)', (co, acc['waba_id'], key, ver, name, body, str(j.get('status') or 'PENDING').upper(), _uid(), ts()))
        conn.commit()
        log_activity('wa_desk.template', f'WhatsApp template {name} sent to Meta')
    return _admin_route(work)


@pages.route('/wa-inbox')
def wa_inbox_page():
    if not _core().current_user():
        return redirect('/')
    with open(os.path.join(ROOT, 'wa-inbox.html'), encoding='utf-8') as f:
        return Response(f.read(), mimetype='text/html')
