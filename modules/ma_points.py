"""
Memory Agent: the list of points and the admin's answers (MA, Wave 1A). Company admins only.

MA (in Claude) compares the client e-mails with the ATS once a day and adds
points: "the CV went to the client on 15 Dec, the ATS still says Interested".
The admin answers yes, no or later. Only a yes changes the ATS, one change per
point, through the same functions the screens use. No AI call here.

  Waiting      asked, no answer yet
  Later        ask again on later_date
  Approved     yes to a point without an ATS change: the admin still has to do it
  Done         the change is made, or the admin did it
  No           closed; only newer proof (an e-mail, or the admin's own words) opens it again
  Out of date  the ATS already had the new value

The present value is read again right before a change. If somebody changed it
after MA asked, nothing is written: the point keeps the new present value and
asks again.

Saved from an e-mail: message id, date, the sender's company and a quote of at
most 200 characters without phone numbers, e-mail addresses or salary.

Routes
  GET  /api/ma/points               ?view=waiting|todo|changed|closed &offset= &q=
  POST /api/ma/points               {"points": [...], "run_as_of"}     add points, end a daily run
  POST /api/ma/points/answer        {"items": [{"number", "name", "new_value", "answer", ...}], "user_words", "confirmed"}
  POST /api/ma/points/<id>/undo     ATS screen only, 7 days
  GET  /ma-desk-ui.js               the screen
"""

import datetime
import json
import os
import re

from flask import Blueprint, Response, request

from modules import register_migration
from modules.insight_capture import _append_client_feedback, family_for, validate_reason
from modules.naukri_screen import names_compatible, norm_name, redact
from modules.ra_notes import _name, company_key, job
from modules.ra_search import Bad, _admin, _body, _int, _lock, _via
from modules.shared import _core, real_user_id, ts

bp = Blueprint('ma_points', __name__, url_prefix='/api/ma')
pages = Blueprint('ma_pages', __name__)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

TYPES = {'stage': 'Stage change', 'interview': 'Interview', 'feedback': 'Feedback waiting', 'reminder': 'Reminder to client', 'no_activity': 'Job with no activity',
         'missing_data': 'Missing data', 'joining': 'Offer and joining', 'client_limit': 'Client limit', 'other': 'Other'}
ACTIONS = ('stage', 'interview', 'interview_result', 'job_status', 'joining_date', 'none')               # client_limit: only through modules/ma_limits.py
SOURCES = {'email': 'E-mail', 'ats': 'ATS', 'admin': 'Your own words'}
OPEN = ('Waiting', 'Later')
RESULTS = ('pass', 'fail', 'hold')
JOB_STATUS = {'active': 'Active', 'hold': 'Hold', 'closed': 'Closed'}
RANK = {'dropped': -1, 'sourced': 0, 'engaged': 1, 'client': 2, 'interview': 3, 'offer': 4, 'placed': 5}
MAX_ADD, MAX_ANSWER, PAGE, UNDO_DAYS, REPEAT_DAYS, MAX_PROOFS = 20, 10, 25, 7, 7, 5


@register_migration
def migrate(conn):
    for sql in (
        '''CREATE TABLE IF NOT EXISTS ma_points (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, number INTEGER NOT NULL,
            type TEXT NOT NULL, action TEXT NOT NULL, same_key TEXT DEFAULT '',
            candidate_id INTEGER DEFAULT 0, mandate_id INTEGER DEFAULT 0, who TEXT DEFAULT '', choices TEXT DEFAULT '[]',
            text TEXT DEFAULT '', old_value TEXT DEFAULT '', new_value TEXT DEFAULT '', details TEXT DEFAULT '{}', changed TEXT DEFAULT '',
            proofs TEXT DEFAULT '[]', status TEXT DEFAULT 'Waiting', later_date TEXT DEFAULT '',
            created_by INTEGER DEFAULT 0, via TEXT DEFAULT '', created_at TEXT DEFAULT '',
            answered_by INTEGER DEFAULT 0, answered_via TEXT DEFAULT '', answered_words TEXT DEFAULT '', answered_at TEXT DEFAULT '',
            done_at TEXT DEFAULT '', result TEXT DEFAULT '{}', undone_at TEXT DEFAULT '', undone_by INTEGER DEFAULT 0,
            UNIQUE (company_id, number)
        )''',
        'CREATE INDEX IF NOT EXISTS idx_ma_points ON ma_points(company_id, status, id)',
        'CREATE INDEX IF NOT EXISTS idx_ma_points_key ON ma_points(company_id, same_key)',
        '''CREATE TABLE IF NOT EXISTS ma_point_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, point_id INTEGER NOT NULL,
            event TEXT NOT NULL, detail TEXT DEFAULT '', words TEXT DEFAULT '', user_id INTEGER DEFAULT 0, via TEXT DEFAULT '', created_at TEXT DEFAULT ''
        )''',
        'CREATE INDEX IF NOT EXISTS idx_ma_log ON ma_point_log(company_id, point_id)',
        '''CREATE TABLE IF NOT EXISTS ma_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, as_of TEXT NOT NULL,
            added INTEGER DEFAULT 0, user_id INTEGER DEFAULT 0, created_at TEXT DEFAULT ''
        )''',
        'CREATE INDEX IF NOT EXISTS idx_ma_runs ON ma_runs(company_id, as_of)',
    ):
        conn.execute(sql)
    conn.commit()


# ══════════════════════════════════════════════════════════════════════════
#  Small helpers
# ══════════════════════════════════════════════════════════════════════════
_MONEY = re.compile(r'(?:₹|\brs\.?|\binr)\s*\d[\d,.]*(?:\s*(?:lpa|lakhs?|lacs?|crores?|cr|l|k)\b)?'
                    r'|\b\d[\d,.]*(?:\s*(?:-|to)\s*\d[\d,.]*)?\s*(?:lpa|lakhs?|lacs?|crores?|cr)\b(?:\s*(?:per annum|p\.?a\.?))?'
                    r'|\b(?:ctc|salary|package)\b\s*(?:is|of|:|-|=)?\s*\d[\d,.]*', re.I)


def clean(v, n):
    return ' '.join(_MONEY.sub('[salary]', redact(v)).split())[:n]


POOL = 'Central Database'                                   # the candidate pool, also as the client name of an old job: never a client


def label(n):
    return 'MA-%d' % n


def _key(v):
    return re.sub(r'[^a-z0-9]+', ' ', str(v or '').lower()).strip()


def _day(v, what):
    try:
        return datetime.datetime.strptime(str(v or '').strip()[:10], '%Y-%m-%d').strftime('%Y-%m-%d')
    except ValueError:
        raise Bad('%s must be a date such as 2026-12-15.' % what)


def _plus(days, base=None):
    return (datetime.datetime.strptime((base or ts())[:10], '%Y-%m-%d') + datetime.timedelta(days=days)).strftime('%Y-%m-%d')


def _js(v, empty):
    try:
        return json.loads(v or '') or empty
    except ValueError:
        return empty


def _bucket(stage):
    from modules.job_pulse import _bucket as f
    return f(stage)


def _log(conn, co, pid, event, detail='', words='', via=''):
    conn.execute('INSERT INTO ma_point_log (company_id, point_id, event, detail, words, user_id, via, created_at) VALUES (?,?,?,?,?,?,?,?)',
                 (co, pid, event, str(detail)[:300], words, int(real_user_id() or 0), via, ts()))


def _cand(conn, co, cid):
    return conn.execute('SELECT c.id, c.name, c.stage, c.mandate_id, c.joining_date, m.role, m.client FROM candidates c LEFT JOIN mandates m ON m.id=c.mandate_id AND m.owner_id=c.owner_id '
                        'WHERE c.id=? AND c.owner_id=?', (cid, co)).fetchone()


def _job_name(r):
    return ', '.join(x for x in ((r['role'] or '').strip(), (r['client'] or '').strip()) if x) if r else ''


# ══════════════════════════════════════════════════════════════════════════
#  Who is meant
# ══════════════════════════════════════════════════════════════════════════
def _find_job(conn, co, d):
    """Mandate id, 0 when none was named. Never a guess: two fitting jobs are refused."""
    if _int(d.get('mandate_id')):
        return job(conn, co, _int(d['mandate_id']))['id']
    want, client = _key(d.get('job')), company_key(d.get('client')) if d.get('client') else ''
    if not want:
        return 0
    rows = [r for r in conn.execute("SELECT id, role, client FROM mandates WHERE owner_id=? AND LOWER(COALESCE(status,''))<>'central'", (co,)).fetchall()
            if _key(r['role']) == want and (not client or company_key(r['client']) == client)]
    if len(rows) != 1:
        raise Bad('%s job has the title "%s". Give the mandate_id.' % ('No' if not rows else 'More than one', str(d['job'])[:80]))
    return rows[0]['id']


def _find_person(conn, co, d, mid):
    """(candidate row or None, [rows to choose from]). Certain only by id, e-mail or phone, or by the full name on a named job."""
    name, sel = str(d.get('name') or '').strip(), 'SELECT id, name, mandate_id FROM candidates WHERE owner_id=? AND '
    if _int(d.get('candidate_id')):
        r = conn.execute(sel + 'id=?', (co, _int(d['candidate_id']))).fetchone()
        if not r:
            raise Bad('Candidate not found.', 404)
        if name and not names_compatible(name, r['name']):
            raise Bad('Candidate %d has another name than "%s".' % (r['id'], name[:60]))
        if mid and r['mandate_id'] != mid:
            raise Bad('Candidate %d is on another job. Use the record of the right job.' % r['id'])
        return r, []
    mail, phone, rows, sure = str(d.get('email') or '').strip().lower(), re.sub(r'\D', '', str(d.get('phone') or ''))[-10:], [], False
    if mail or len(phone) == 10:
        rows = [r for r in conn.execute(sel + "((?<>'' AND LOWER(TRIM(COALESCE(email,'')))=?) OR (?<>'' AND REPLACE(REPLACE(COALESCE(phone,''),' ',''),'-','') LIKE ?))",
                                        (co, mail, mail, phone if len(phone) == 10 else '', '%' + phone)).fetchall()]
        sure = bool(rows) and all(not name or names_compatible(name, r['name']) for r in rows)
    if not rows:
        words = set(norm_name(name).split())
        if not words:
            raise Bad('Say who is meant: candidate_id, email, phone, or the name.')
        rows = [r for r in conn.execute(sel + 'LOWER(name) LIKE ?', (co, '%' + max(words, key=len) + '%')).fetchall() if words <= set(norm_name(r['name']).split())]
        full = [r for r in rows if len(words) > 1 and norm_name(r['name']) == norm_name(name)]
        rows, sure = full or rows, bool(full and mid)
    here = [r for r in rows if r['mandate_id'] == mid] if mid else rows
    if not rows:
        raise Bad('Nobody in the ATS fits "%s". Nothing was saved.' % (name or 'this e-mail or phone')[:60], 404)
    if sure and len(here) == 1:
        return here[0], []
    if len(here or rows) > 10:
        raise Bad('%d people fit "%s". Give the job, the e-mail or the phone.' % (len(here or rows), name[:60]))
    return None, list(here or rows)


# ══════════════════════════════════════════════════════════════════════════
#  Values: what MA suggests, and what the ATS says now
# ══════════════════════════════════════════════════════════════════════════
def _new_value(conn, co, d, action, mid):
    """(new value as shown, details) of one suggested change; a wrong one is refused here, not when the admin says yes."""
    v = str(d.get('new_value') or '').strip()
    if action == 'none':
        return '', {}
    if action == 'stage':
        from modules.team_chat import _stages
        st = next((s for s in _stages() if s.lower() == v.lower()), None)
        if not st:
            raise Bad('"%s" is not a stage. The stages are: %s.' % (v[:60], ', '.join(_stages())))
        det = {}
        if d.get('reason_code'):
            fb = redact(d.get('client_feedback') or '')[:1500]
            try:
                validate_reason(st, d['reason_code'], fb)
            except ValueError as e:
                raise Bad(str(e))
            det = {'reason_code': str(d['reason_code']).strip().lower(), 'reason_detail': clean(d.get('reason_detail'), 200), 'client_feedback': fb}
        elif d.get('client_feedback') or d.get('reason_detail'):
            raise Bad('client_feedback and reason_detail need a reason_code.')
        return st, det
    if action == 'interview':
        m = re.match(r'^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(?::\d{2})?$', v)
        try:
            at = datetime.datetime.strptime('%s %s' % m.groups(), '%Y-%m-%d %H:%M') if m else None
        except ValueError:
            at = None
        if not at:
            raise Bad('For an interview new_value is the Indian date and time, such as 2027-01-03 11:00.')
        mode = str(d.get('mode') or '').strip().lower()
        if mode and mode not in _core().INTERVIEW_MODES:
            raise Bad('mode must be one of: %s.' % ', '.join(_core().INTERVIEW_MODES))
        return at.strftime('%Y-%m-%d %H:%M'), {'round_name': clean(d.get('round_name'), 60) or 'Interview', 'mode': mode, 'interviewer': clean(d.get('interviewer'), 80)}
    if action == 'interview_result':
        if v.lower() not in RESULTS:
            raise Bad('For an interview result new_value must be pass, fail or hold.')
        return v.lower(), {'interview_id': _int(d.get('interview_id'))}
    if action == 'job_status':
        if not mid:
            raise Bad('A job status needs the mandate_id.')
        if v.lower() not in JOB_STATUS:
            raise Bad('A job can be set to Active, Hold or Closed.')
        return JOB_STATUS[v.lower()], {}
    return _day(v, 'The joining date'), {}


def _pick_interview(conn, co, cid, det):
    rows = conn.execute("SELECT id, round_name, scheduled_at, result FROM interviews WHERE candidate_id=? AND owner_id=? AND COALESCE(status,'') NOT IN ('cancelled','no_show') ORDER BY scheduled_at DESC",
                        (cid, co)).fetchall()
    if det.get('interview_id'):
        r = next((x for x in rows if x['id'] == det['interview_id']), None)
        if not r:
            raise Bad('This interview is not on this candidate, or it was cancelled.')
        return r
    past = [x for x in rows if (x['scheduled_at'] or '')[:16].replace('T', ' ') <= ts()[:16].replace('T', ' ') and (x['result'] or '') in ('', 'pending')]
    if len(past) != 1:
        raise Bad('%s past interview without a result. Give the interview_id.' % ('There is no' if not past else 'There is more than one'))
    det['interview_id'] = past[0]['id']
    return past[0]


def present(conn, co, action, cid, mid, det, new=''):
    """(what the ATS says now, as text; True when that already is the new value)."""
    if action == 'none':
        return '', False
    if action == 'client_limit':
        from modules import ma_limits
        return ma_limits.now(conn, co, det)
    if action == 'job_status':
        r = conn.execute('SELECT status FROM mandates WHERE id=? AND owner_id=?', (mid, co)).fetchone()
        if not r or (r['status'] or '') == 'central':
            raise Bad('This job is not in the ATS any more.', 404)
        now = str(r['status'] or 'active').lower()
        now = JOB_STATUS.get(now, now.capitalize())
        return now, now == new
    c = _cand(conn, co, cid)
    if not c:
        raise Bad('This candidate is not in the ATS any more.', 404)
    if action == 'stage':
        return c['stage'] or '', _key(c['stage']) == _key(new)
    if action == 'joining_date':
        now = (c['joining_date'] or '')[:10]
        return now or 'not saved', now == new
    if action == 'interview_result':
        r = conn.execute('SELECT round_name, scheduled_at, result FROM interviews WHERE id=? AND candidate_id=?', (det['interview_id'], cid)).fetchone()
        if not r:
            raise Bad('This interview is not in the ATS any more.', 404)
        return r['result'] or 'no result', (r['result'] or '').lower() == new
    rows = [(r['round_name'], (r['scheduled_at'] or '')[:16].replace('T', ' ')) for r in conn.execute(
        "SELECT round_name, scheduled_at FROM interviews WHERE candidate_id=? AND owner_id=? AND COALESCE(status,'') NOT IN ('cancelled','no_show') ORDER BY scheduled_at", (cid, co))]
    coming = [r for r in rows if r[1][:10] >= ts()[:10]]
    # the stage belongs to it, because adding an interview moves the stage
    return '%s (stage: %s)' % ('; '.join('%s %s' % r for r in coming) or 'no interview planned', c['stage'] or 'none'), any(r[1] == new for r in rows)


def warnings(conn, co, p, now):
    """What the admin must have seen before a yes."""
    out, c = [], _cand(conn, co, p['candidate_id']) if p['candidate_id'] else None
    if p['changed']:
        out.append(p['changed'])
    if p['action'] in ('stage', 'interview') and c:
        to = 'Interview Inprocess' if p['action'] == 'interview' else p['new_value']
        a, b = _bucket(c['stage']), _bucket(to)
        if b == 'placed' and 'offer' in to.lower():
            b = 'offer'
        if _key(to) == 'joined' and a in ('offer', 'placed') and _key(c['stage']) != 'joined':
            if (c['joining_date'] or '')[:10] > ts()[:10]:
                out.append('The joining date is still to come: %s.' % c['joining_date'][:10])
        elif a in ('offer', 'placed'):
            out.append('This person is already at %s.' % c['stage'])
        elif a == 'dropped' and b != 'dropped':
            out.append('This person is marked %s now.' % c['stage'])
        elif b != 'dropped' and RANK.get(b, 0) < RANK.get(a, 0):
            out.append('The stage goes backwards: from %s to %s.' % (c['stage'], to))
        if p['action'] == 'interview':
            if _key(c['stage']) != _key(to):
                out.append('Adding it also moves the stage from %s to Interview Inprocess.' % (c['stage'] or 'none'))
            if not now.startswith('no interview planned'):
                out.append('There is already an interview planned: %s.' % now)
            if p['new_value'] < ts()[:16].replace('T', ' '):
                out.append('This date is in the past.')
    return out


# ══════════════════════════════════════════════════════════════════════════
#  Adding points
# ══════════════════════════════════════════════════════════════════════════
def _proof(d):
    p = d.get('proof') if isinstance(d.get('proof'), dict) else {}
    src = str(p.get('source') or '').strip().lower()
    if src not in SOURCES:
        raise Bad('proof.source must be email, ats or admin.')
    day = _day(p.get('date') or (ts() if src == 'ats' else ''), 'proof.date')
    if day > ts()[:10]:
        raise Bad('proof.date is in the future.')
    out = {'source': src, 'date': day, 'message_id': re.sub(r'\s+', '', str(p.get('message_id') or ''))[:200], 'quote': clean(p.get('quote'), 200)}
    frm = str(p.get('from_company') or '').strip()
    out['from_company'] = clean(frm.split('@')[-1].strip(' >') if '@' in frm else frm, 80)
    if src == 'email' and not (out['message_id'] and out['quote']):
        raise Bad('An e-mail as proof needs message_id and a short quote.')
    if src == 'admin' and not out['quote']:
        raise Bad('Write in quote what the admin said.')
    return out


def _same(conn, co, key, cids, mid):
    """The newest earlier point about the same thing."""
    for r in conn.execute('SELECT * FROM ma_points WHERE company_id=? AND same_key=? ORDER BY id DESC', (co, key)).fetchall():
        ids = {r['candidate_id']} if r['candidate_id'] else set(_js(r['choices'], []))
        if (ids & cids) if (ids or cids) else r['mandate_id'] == mid:
            return r
    return None


def _newer(proof, old):
    """Is this really news against a closed point? The ATS's own daily numbers never are."""
    if proof['source'] == 'ats':
        return False
    seen = _js(old['proofs'], [])
    if proof['message_id'] and any(x.get('message_id') == proof['message_id'] for x in seen):
        return False
    return proof['date'] > max([x.get('date') or '' for x in seen] or [''])


def add_one(conn, co, d, via):
    """Save one point. Returns what happened to it. The caller holds the lock."""
    if not isinstance(d, dict):
        raise Bad('A point must be an object.')
    typ, action = str(d.get('type') or '').strip().lower(), str(d.get('change') or 'none').strip().lower()
    if typ not in TYPES or typ == 'client_limit':
        raise Bad('type must be one of: %s.' % ', '.join(t for t in TYPES if t != 'client_limit'))
    if action not in ACTIONS:
        raise Bad('change must be one of: %s.' % ', '.join(ACTIONS))
    text = clean(d.get('text'), 240)
    if len(text) < 5:
        raise Bad('text is required: the question to the admin in one line.')
    proof, mid = _proof(d), _find_job(conn, co, d)
    person = any(str(d.get(k) or '').strip() for k in ('candidate_id', 'name', 'email', 'phone'))
    if action in ('stage', 'interview', 'interview_result', 'joining_date') and not person:
        raise Bad('This change needs a person.')
    if action == 'job_status' and person:
        raise Bad('A job status is about the job, not a person.')
    if not person and not mid and typ != 'other':
        raise Bad('Say which person or job this is about.')
    c, choices = _find_person(conn, co, d, mid) if person else (None, [])
    if c:
        mid = c['mandate_id']
    new, det = _new_value(conn, co, d, action, mid)
    old, cid = '', c['id'] if c else 0
    if action == 'interview_result':
        if not c:
            raise Bad('More than one record fits this person. Give the candidate_id.')
        _pick_interview(conn, co, cid, det)
    if c or (action == 'job_status'):
        old, already = present(conn, co, action, cid, mid, det, new)
        if already:
            return {'result': 'already in the ATS', 'saved': False}
    # for a point without a change, the type (and for Other the message or the words) says what it is about
    what = _key(new) + ('#%d' % det['interview_id'] if action == 'interview_result' else '') if action != 'none' else (proof['message_id'] or _key(text)) if typ == 'other' else ''
    key = '|'.join((action if action != 'none' else typ, what))[:300]
    ids = {cid} if cid else {x['id'] for x in choices}
    return save_point(conn, co, via, typ, action, key, ids, mid, '' if c or not person else clean(d.get('name'), 80), choices, text, old, new, det, proof, cid)


def save_point(conn, co, via, typ, action, key, ids, mid, who, choices, text, old, new, det, proof, cid=0, again=False):
    """Save one checked point, unless the same thing was asked before. The caller holds the lock.
    again: the caller knows that a closed point may be asked anew, such as for another joining date."""
    was = _same(conn, co, key, ids, mid)
    if was:
        num = label(was['number'])
        if was['status'] in OPEN + ('Approved',):
            ps = _js(was['proofs'], [])
            if proof['source'] != 'ats' and not any(x.get('message_id') == proof['message_id'] and x.get('date') == proof['date'] for x in ps):
                conn.execute('UPDATE ma_points SET proofs=? WHERE id=?', (json.dumps((ps + [proof])[-MAX_PROOFS:], ensure_ascii=False), was['id']))
            return {'result': {'Waiting': 'already waiting', 'Later': 'the admin said later', 'Approved': 'approved, the admin still has to do it'}[was['status']], 'saved': False, 'number': num}
        again = again or was['status'] == 'Done' and action == 'none' and (was['done_at'] or '')[:10] <= _plus(-REPEAT_DAYS)
        if not again and not _newer(proof, was):
            return {'result': 'closed before (%s) and there is no newer proof' % was['status'], 'saved': False, 'number': num}
    n = (conn.execute('SELECT MAX(number) FROM ma_points WHERE company_id=?', (co,)).fetchone()[0] or 0) + 1
    pid = conn.execute('INSERT INTO ma_points (company_id, number, type, action, same_key, candidate_id, mandate_id, who, choices, text, old_value, new_value, details, proofs, created_by, via, created_at) '
                       'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (co, n, typ, action, key, cid, mid, who, json.dumps([x['id'] for x in choices]), text, old, new,
                        json.dumps(det, ensure_ascii=False), json.dumps([proof], ensure_ascii=False), int(real_user_id() or 0), via, ts())).lastrowid
    _log(conn, co, pid, 'asked', 'again, with newer proof than %s' % label(was['number']) if was else '', via=via)
    return dict({'result': 'saved', 'saved': True, 'number': label(n)}, **({'choose_from': [_choice(conn, co, x['id']) for x in choices]} if choices else {}))


def _choice(conn, co, cid):
    c = _cand(conn, co, cid)
    return {'candidate_id': cid, 'name': c['name'] or '', 'job': _job_name(c), 'stage': c['stage'] or ''} if c else None


def settle(conn, co):
    """Close points the ATS has answered itself, and forget the words about people who were deleted. The caller holds the lock."""
    for p in conn.execute("SELECT * FROM ma_points WHERE company_id=? AND ((candidate_id>0 AND NOT EXISTS (SELECT 1 FROM candidates c WHERE c.id=ma_points.candidate_id)) "
                          "OR status IN ('Waiting','Later'))", (co,)).fetchall():
        ids = [p['candidate_id']] if p['candidate_id'] else _js(p['choices'], [])
        if ids and not any(_cand(conn, co, x) for x in ids):
            if p['proofs'] != '[]' or p['text']:
                conn.execute("UPDATE ma_points SET who='', text='', proofs='[]', details='{}', result='{}', answered_words='', changed='', status=CASE WHEN status IN ('Waiting','Later','Approved') THEN 'Out of date' ELSE status END WHERE id=?", (p['id'],))
                conn.execute("UPDATE ma_point_log SET words='', detail='' WHERE company_id=? AND point_id=?", (co, p['id']))
                _log(conn, co, p['id'], 'the person was deleted')
            continue
        if p['status'] in OPEN and state(conn, co, p)[0] == 'Out of date':
            conn.execute("UPDATE ma_points SET status='Out of date' WHERE id=?", (p['id'],))
            _log(conn, co, p['id'], 'out of date', 'the ATS already has the new value')


def state(conn, co, p):
    """(status as of now, present value). Nothing is written, so a read stays a read."""
    st = p['status']
    if st not in OPEN:
        return st, p['old_value']
    if st == 'Later' and p['later_date'] <= ts()[:10]:
        st = 'Waiting'
    if p['action'] == 'none' or (not p['candidate_id'] and p['action'] not in ('job_status', 'client_limit')):
        return st, ''
    try:
        now, already = present(conn, co, p['action'], p['candidate_id'], p['mandate_id'], _js(p['details'], {}), p['new_value'])
    except Bad:
        return 'Out of date', ''
    return ('Out of date' if already else st), now


# ══════════════════════════════════════════════════════════════════════════
#  Showing points
# ══════════════════════════════════════════════════════════════════════════
def out(conn, co, p, full=True):
    st, now = state(conn, co, p)
    c = _cand(conn, co, p['candidate_id']) if p['candidate_id'] else None
    m = c or (conn.execute('SELECT role, client FROM mandates WHERE id=? AND owner_id=?', (p['mandate_id'], co)).fetchone() if p['mandate_id'] else None)
    det, proofs = _js(p['details'], {}), _js(p['proofs'], [])
    x = {'number': label(p['number']), 'type': TYPES.get(p['type'], p['type']), 'status': st, 'name': (c['name'] or '') if c else p['who'], 'job': _job_name(m), 'text': p['text']}
    if p['action'] != 'none':
        x.update(change=p['action'], now=now if st in OPEN else p['old_value'], new_value=p['new_value'])
    warn = warnings(conn, co, p, now) if st in OPEN else []
    if warn:
        x['warnings'] = warn
    if not p['candidate_id'] and st in OPEN and _js(p['choices'], []):
        x['choose_from'] = [y for y in (_choice(conn, co, i) for i in _js(p['choices'], [])) if y]
    if proofs:
        pr = proofs[-1]
        x['proof'] = {k: pr[k] for k in ('source', 'date', 'from_company', 'quote') if pr.get(k)}
    if p['later_date'] and p['status'] == 'Later':
        x['later_date'] = p['later_date']
    if not full:
        return x
    from modules.insight_capture import reason_label
    if det.get('reason_code'):
        x['reason'] = ': '.join(y for y in (reason_label(det['reason_code'], family_for(p['new_value'])), det.get('reason_detail')) if y)
        x['client_feedback'] = det.get('client_feedback') or ''
    if p['action'] == 'interview':
        x['interview'] = {k: v for k, v in det.items() if v}
    x.update(id=p['id'], candidate_id=p['candidate_id'], mandate_id=p['mandate_id'], proofs=[dict(q, source_name=SOURCES.get(q.get('source'), '')) for q in proofs], asked_at=p['created_at'])
    if p['answered_at']:
        x['answered'] = {'by': _name(conn, p['answered_by']), 'via': p['answered_via'], 'words': p['answered_words'], 'at': p['answered_at']}
    if p['undone_at']:
        x['undone'] = {'by': _name(conn, p['undone_by']), 'at': p['undone_at']}
    x['can_undo'] = p['status'] == 'Done' and p['action'] != 'none' and (p['done_at'] or '')[:10] >= _plus(-UNDO_DAYS)
    return x


ORDER = {'joining': 0, 'interview': 2, 'feedback': 3, 'reminder': 3, 'stage': 4}      # 1 is money (Wave 2)


def order(p):
    """Offer and joining, money, interviews, CVs waiting with the client, stage corrections, the rest."""
    if p['action'] == 'joining_date' or (p['action'] == 'stage' and _bucket(p['new_value']) in ('offer', 'placed')):
        return 0
    if p['action'] in ('interview', 'interview_result'):
        return 2
    return ORDER.get(p['type'], 5)


def waiting(conn, co):
    """Every point that waits for an answer today, most important first: [(row, status)]."""
    rows = conn.execute("SELECT * FROM ma_points WHERE company_id=? AND status IN ('Waiting','Later') ORDER BY id", (co,)).fetchall()
    return sorted((p for p in rows if state(conn, co, p)[0] == 'Waiting'), key=lambda p: (order(p), p['id']))


@bp.route('/points', methods=['GET'])
@_admin
def points(conn, co):
    """Points of the Memory Agent: ?view=waiting (default), todo (yes, but the admin still has to do it), changed (made in the ATS) or closed (No, Later, Out of date, done). 25 per page."""
    view, offset = request.args.get('view') or 'waiting', max(0, _int(request.args.get('offset')))
    wait = waiting(conn, co)
    ids, sql = {p['id'] for p in wait}, 'SELECT * FROM ma_points WHERE company_id=? AND %s ORDER BY COALESCE(NULLIF(done_at,\'\'),NULLIF(answered_at,\'\'),created_at) DESC, id DESC'
    if view == 'waiting':
        rows = wait
    elif view == 'todo':
        rows = conn.execute(sql % "status='Approved'", (co,)).fetchall()
    elif view == 'changed':
        rows = conn.execute(sql % "action<>'none' AND done_at<>''", (co,)).fetchall()
    elif view == 'closed':
        rows = [p for p in conn.execute(sql % "status<>'Approved' AND NOT (action<>'none' AND done_at<>'')", (co,)).fetchall() if p['id'] not in ids]
    else:
        raise Bad('view must be waiting, todo, changed or closed.')
    q = _key(request.args.get('q'))
    if q:
        rows = [p for p in rows if q in _key(' '.join((label(p['number']), p['text'], p['who'], (_cand(conn, co, p['candidate_id']) or {'name': ''})['name'] or '')))]
    n = lambda w: conn.execute('SELECT COUNT(*) FROM ma_points WHERE company_id=? AND ' + w, (co,)).fetchone()[0]
    end = offset + PAGE
    return {'view': view, 'points': [out(conn, co, p) for p in rows[offset:end]], 'total': len(rows), 'next_offset': end if end < len(rows) else None,
            'waiting': len(wait), 'todo': n("status='Approved'"), 'last_read': last_run(conn, co)}


def last_run(conn, co):
    return conn.execute('SELECT MAX(as_of) FROM ma_runs WHERE company_id=?', (co,)).fetchone()[0] or ''


@bp.route('/points', methods=['POST'])
@_admin
def add(conn, co):
    d = _body()
    items, as_of = d.get('points') or [], str(d.get('run_as_of') or '').strip()
    if not isinstance(items, list) or len(items) > MAX_ADD:
        raise Bad('At most %d points in one call.' % MAX_ADD)
    if as_of and not re.match(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$', as_of):
        raise Bad('run_as_of is the as_of of the daily read, copied exactly.')
    if as_of > ts():
        raise Bad('run_as_of is in the future.')
    if not items and not as_of:
        raise Bad('Nothing to save.')
    _lock(conn)
    settle(conn, co)
    res = []
    for i, x in enumerate(items, 1):
        try:
            res.append(dict({'item': i}, **add_one(conn, co, x, _via(d))))
        except Bad as e:
            res.append({'item': i, 'result': 'refused', 'saved': False, 'error': str(e)})
    refused = sum(1 for r in res if r['result'] == 'refused')
    ended = bool(as_of) and not refused
    if ended and as_of > last_run(conn, co):
        conn.execute('INSERT INTO ma_runs (company_id, as_of, added, user_id, created_at) VALUES (?,?,?,?,?)', (co, as_of, sum(r['saved'] for r in res), int(real_user_id() or 0), ts()))
    conn.commit()
    r = {'results': res, 'saved': sum(x['saved'] for x in res), 'waiting': len(waiting(conn, co)), 'last_read': last_run(conn, co)}
    if as_of and refused:
        r['note'] = 'The run is not ended, because %d points were refused. Correct them, or send run_as_of again without points to end it.' % refused
    return r


# ══════════════════════════════════════════════════════════════════════════
#  Answers and changes
# ══════════════════════════════════════════════════════════════════════════
def _number(v):
    m = re.match(r'^(?:MA-)?(\d+)$', str(v or '').strip(), re.I)
    return int(m.group(1)) if m else 0


def _last_move(conn, cid):
    return conn.execute("SELECT MAX(id) FROM stage_history WHERE candidate_id=? AND COALESCE(to_stage,'')<>'' AND COALESCE(from_stage,'')<>to_stage", (cid,)).fetchone()[0] or 0


def _apply(conn, co, p, via):
    """Make the change of one point. Returns what is needed for Undo. No commit."""
    core, cid, det, new = _core(), p['candidate_id'], _js(p['details'], {}), p['new_value']
    pr = (_js(p['proofs'], []) or [{}])[-1]
    note = '%s: %s of %s' % (label(p['number']), {'email': 'e-mail', 'admin': "the admin's words"}.get(pr.get('source'), 'ATS check'), pr.get('date') or ts()[:10])
    c = _cand(conn, co, cid) if cid else None
    if p['action'] == 'stage':
        core.apply_stage_move(conn, cid, dict(det, stage=new, note=note), c['stage'])
        r = conn.execute('SELECT MAX(id) FROM candidate_reasons WHERE owner_id=? AND candidate_id=?', (co, cid)).fetchone()[0] if det.get('reason_code') else 0
        return {'old': c['stage'], 'move': _last_move(conn, cid), 'reason_id': r or 0}
    if p['action'] == 'interview':
        iid = core.insert_interview(conn, cid, c['mandate_id'], co, {'round_name': det.get('round_name') or 'Interview', 'mode': det.get('mode'), 'interviewer': det.get('interviewer'),
                                                                     'scheduled_at': new.replace(' ', 'T')})
        return {'old': c['stage'], 'move': _last_move(conn, cid), 'interview_id': iid}
    if p['action'] == 'interview_result':
        iv = conn.execute('SELECT status, result FROM interviews WHERE id=? AND candidate_id=?', (det['interview_id'], cid)).fetchone()
        st = core.write_interview_result(conn, det['interview_id'], iv['status'], new)
        return {'old': iv['result'] or '', 'old_status': iv['status'] or 'scheduled', 'status': st, 'interview_id': det['interview_id']}
    if p['action'] == 'client_limit':
        from modules import ma_limits
        return ma_limits.save(conn, co, det, pr, p['number'], via)
    if p['action'] == 'job_status':
        r = conn.execute('SELECT status FROM mandates WHERE id=? AND owner_id=?', (p['mandate_id'], co)).fetchone()
        conn.execute('UPDATE mandates SET status=? WHERE id=? AND owner_id=?', (new.lower(), p['mandate_id'], co))
        return {'old': r['status'] or 'active'}
    conn.execute('UPDATE candidates SET joining_date=?, updated_at=? WHERE id=? AND owner_id=?', (new, ts(), cid, co))
    return {'old': c['joining_date'] or ''}


def _tell(p, res, undone=False):
    """The journey and audit lines, which open their own connection: after the commit."""
    core, tail = _core(), ' (%s%s)' % (label(p['number']), ', undone' if undone else '')
    if p['action'] == 'job_status':
        a, b = res['old'], p['new_value'].lower()
        core.log_audit('mandate', p['mandate_id'], 'status', b if undone else a, a if undone else b)
    elif p['action'] == 'interview':
        core.log_candidate_event(p['candidate_id'], 'note', 'Interview %s: %s' % ('cancelled' if undone else 'scheduled', p['new_value']) + tail)
    elif p['action'] == 'interview_result':
        core.log_candidate_event(p['candidate_id'], 'note', 'Interview result: %s' % ((res['old'] or 'none') if undone else p['new_value']) + tail)
    elif p['action'] == 'joining_date':
        core.log_candidate_event(p['candidate_id'], 'note', 'Joining date: %s' % ((res['old'] or 'none') if undone else p['new_value']) + tail)
        core.log_audit('candidate', p['candidate_id'], 'joining_date', p['new_value'] if undone else res['old'], res['old'] if undone else p['new_value'])


def answer_one(conn, co, x, words, via):
    """One answer in one short transaction."""
    if not isinstance(x, dict):
        raise Bad('An answer must be an object.')
    ans = str(x.get('answer') or '').strip().lower()
    if ans not in ('yes', 'no', 'later', 'done'):
        raise Bad('answer must be yes, no, later or done.')
    _lock(conn)
    p = conn.execute('SELECT * FROM ma_points WHERE company_id=? AND number=?', (co, _number(x.get('number')))).fetchone()
    if not p:
        raise Bad('There is no point with this number.', 404)
    who, uid = {'answered_by': int(real_user_id() or 0), 'answered_via': via, 'answered_words': words, 'answered_at': ts()}, None
    if ans == 'done':
        if p['status'] != 'Approved':
            raise Bad('Only an approved point without a change in the ATS can be marked as done.', 409)
        conn.execute("UPDATE ma_points SET status='Done', done_at=? WHERE id=?", (ts(), p['id']))
        _log(conn, co, p['id'], 'done', words=words, via=via)
        conn.commit()
        return {'result': 'done'}
    if p['status'] not in OPEN:
        raise Bad('This point is already closed: %s.' % p['status'], 409)
    cid, choices = p['candidate_id'], _js(p['choices'], [])
    if not cid and choices and ans == 'yes':
        cid = _int(x.get('candidate_id'))
        if cid not in choices:
            raise Bad('First choose which record is meant (candidate_id).', 409)
    c = _cand(conn, co, cid) if cid else None
    if cid and not c:
        raise Bad('This candidate is not in the ATS any more.', 404)
    m = c or (conn.execute('SELECT role, client FROM mandates WHERE id=? AND owner_id=?', (p['mandate_id'], co)).fetchone() if p['mandate_id'] else None)
    # the caller must name the very point the admin saw
    shown = _key(x.get('name'))
    fits = {_key(v) for v in ((c['name'], p['who']) if c else (p['who'],) if p['who'] else (m['role'], _job_name(m)) if m else (TYPES[p['type']],))} - {''}
    if shown not in fits and (shown or c or m or p['who']):
        raise Bad('The name does not fit this point. Read the points again.', 409)
    if _key(x.get('new_value')) != _key(p['new_value']):
        raise Bad('The new value does not fit this point (%s). Read the points again.' % (p['new_value'] or 'it has none'), 409)
    if ans != 'yes':
        later = ''
        if ans == 'later':
            later = _day(x.get('later_date') or _plus(7), 'later_date')
            if not ts()[:10] < later <= _plus(180):
                raise Bad('later_date must be after today and within 180 days.')
        conn.execute('UPDATE ma_points SET status=?, later_date=?, answered_by=?, answered_via=?, answered_words=?, answered_at=? WHERE id=?',
                     ('No' if ans == 'no' else 'Later', later, *who.values(), p['id']))
        _log(conn, co, p['id'], 'no' if ans == 'no' else 'later', later, words, via)
        conn.commit()
        return dict({'result': 'closed' if ans == 'no' else 'asked again on ' + later})
    if cid != p['candidate_id']:
        det = _js(p['details'], {})
        now, _a = present(conn, co, p['action'], cid, c['mandate_id'], det, p['new_value'])
        conn.execute('UPDATE ma_points SET candidate_id=?, mandate_id=?, old_value=? WHERE id=?', (cid, c['mandate_id'], now, p['id']))
        _log(conn, co, p['id'], 'record chosen', _job_name(c), words, via)
        p = conn.execute('SELECT * FROM ma_points WHERE id=?', (p['id'],)).fetchone()
    if p['action'] == 'none':
        conn.execute("UPDATE ma_points SET status='Approved', answered_by=?, answered_via=?, answered_words=?, answered_at=? WHERE id=?", (*who.values(), p['id']))
        _log(conn, co, p['id'], 'yes', words=words, via=via)
        conn.commit()
        return {'result': 'approved', 'note': 'Nothing changes in the ATS. It is on the To do list until it is marked as done.'}
    now, already = present(conn, co, p['action'], p['candidate_id'], p['mandate_id'], _js(p['details'], {}), p['new_value'])
    if already:
        conn.execute("UPDATE ma_points SET status='Out of date' WHERE id=?", (p['id'],))
        _log(conn, co, p['id'], 'out of date', 'the ATS already has the new value')
        conn.commit()
        return {'result': 'the ATS already has this value', 'now': now}
    if now != p['old_value']:
        msg = 'Changed after this was asked: it was %s, now it is %s.' % (p['old_value'], now)
        conn.execute("UPDATE ma_points SET old_value=?, changed=?, status='Waiting' WHERE id=?", (now, msg, p['id']))
        _log(conn, co, p['id'], 'not changed', msg, words, via)
        conn.commit()
        return {'result': 'not changed', 'changed': False, 'error': msg + ' Nothing was written. Ask again with both values.', 'was': p['old_value'], 'now': now, 'new_value': p['new_value']}
    warn = warnings(conn, co, p, now)
    if warn and x.get('warnings_seen') is not True:
        conn.commit()                                       # a chosen record stays chosen
        return {'result': 'not changed', 'changed': False, 'warnings': warn, 'error': 'Show these warnings to the admin first, then answer with warnings_seen: true.', 'now': now}
    res = _apply(conn, co, p, via)
    conn.execute("UPDATE ma_points SET status='Done', done_at=?, result=?, answered_by=?, answered_via=?, answered_words=?, answered_at=? WHERE id=?",
                 (ts(), json.dumps(res), *who.values(), p['id']))
    _log(conn, co, p['id'], 'yes, changed', '%s to %s' % (now, p['new_value']), words, via)
    conn.commit()
    _tell(p, res)
    return {'result': 'changed', 'changed': True, 'was': now, 'now': p['new_value'], 'undo_until': _plus(UNDO_DAYS)}


@bp.route('/points/answer', methods=['POST'])
@_admin
def answer(conn, co):
    d = _body()
    via, items, words = _via(d), d.get('items'), ' '.join(str(d.get('user_words') or '').split())[:500]
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ANSWER:
        raise Bad('Send 1 to %d answers in one call.' % MAX_ANSWER)
    if d.get('confirmed') is not True:
        raise Bad('Only after the admin clearly answered exactly these points: confirmed must be true.')
    if via == 'claude' and not words:
        raise Bad('user_words is required: what the admin said, word for word.')
    nums = [_number(x.get('number')) if isinstance(x, dict) else 0 for x in items]
    if len(set(nums)) != len(nums):
        raise Bad('The same point is there twice.')
    res = []
    for x, n in zip(items, nums):
        try:
            res.append(dict({'number': label(n)}, **answer_one(conn, co, x, words, via)))
        except (Bad, ValueError) as e:
            conn.rollback()
            res.append({'number': label(n), 'result': 'refused', 'error': str(e)})
        except Exception as e:                              # one broken point must not lose the answers after it
            conn.rollback()
            print('[ma] point %s failed: %s: %s' % (n, type(e).__name__, e))
            res.append({'number': label(n), 'result': 'refused', 'error': 'The change could not be made. Nothing was written for this point.'})
    return {'results': res, 'changed': sum(1 for r in res if r.get('changed')), 'waiting': len(waiting(conn, co))}


@bp.route('/points/<int:pid>/undo', methods=['POST'])
@_admin
def undo(conn, co, pid):
    if _via(_body()) == 'claude':
        raise Bad('Undo is on the ATS screen only: MA Desk.', 403)
    _lock(conn)
    p = conn.execute('SELECT * FROM ma_points WHERE id=? AND company_id=?', (pid, co)).fetchone()
    if not p:
        raise Bad('Not found.', 404)
    if p['status'] != 'Done' or p['action'] == 'none':
        raise Bad('There is no change to undo.', 409)
    if (p['done_at'] or '')[:10] < _plus(-UNDO_DAYS):
        raise Bad('Undo is possible for %d days only.' % UNDO_DAYS, 409)
    res, det, cid = _js(p['result'], {}), _js(p['details'], {}), p['candidate_id']
    c = _cand(conn, co, cid) if cid else None
    since = lambda: Bad('Something else was changed since. Correct it by hand.', 409)
    if p['action'] == 'client_limit':
        from modules import ma_limits
        if not ma_limits.unsave(conn, co, res):
            raise since()
    elif p['action'] == 'job_status':
        if present(conn, co, 'job_status', 0, p['mandate_id'], {})[0] != p['new_value']:
            raise since()
        conn.execute('UPDATE mandates SET status=? WHERE id=? AND owner_id=?', (res['old'], p['mandate_id'], co))
    elif not c:
        raise Bad('This candidate is not in the ATS any more.', 404)
    elif p['action'] == 'joining_date':
        if (c['joining_date'] or '')[:10] != p['new_value']:
            raise since()
        conn.execute('UPDATE candidates SET joining_date=?, updated_at=? WHERE id=?', (res['old'], ts(), cid))
    elif p['action'] == 'interview_result':
        iv = conn.execute('SELECT status, result FROM interviews WHERE id=? AND candidate_id=?', (res['interview_id'], cid)).fetchone()
        if not iv or iv['result'] != p['new_value'] or iv['status'] != res['status']:
            raise since()
        conn.execute('UPDATE interviews SET status=?, result=? WHERE id=?', (res['old_status'], res['old'], res['interview_id']))
    else:
        to = 'Interview Inprocess' if p['action'] == 'interview' else p['new_value']
        if c['stage'] != to or _last_move(conn, cid) != res['move']:
            raise since()
        if p['action'] == 'interview':
            iv = conn.execute('SELECT status, result, scheduled_at FROM interviews WHERE id=? AND candidate_id=?', (res['interview_id'], cid)).fetchone()
            if not iv or iv['status'] != 'scheduled' or iv['result'] or (iv['scheduled_at'] or '')[:16].replace('T', ' ') != p['new_value']:
                raise since()
            conn.execute("UPDATE interviews SET status='cancelled', cancelled_at=? WHERE id=?", (ts(), res['interview_id']))
        _core().apply_stage_move(conn, cid, {'stage': res['old'], 'note': '%s undone' % label(p['number'])}, to)
        if res.get('reason_id'):                            # the rejection never was: its reason must not count
            conn.execute('DELETE FROM candidate_reasons WHERE id=? AND owner_id=? AND candidate_id=?', (res['reason_id'], co, cid))
            if det.get('client_feedback'):
                _append_client_feedback(conn, co, cid, to, 'the feedback above was undone (%s)' % label(p['number']))
    conn.execute("UPDATE ma_points SET status='No', undone_at=?, undone_by=? WHERE id=?", (ts(), int(real_user_id() or 0), pid))
    _log(conn, co, pid, 'undone', 'back to %s' % (res['old'] or 'empty'), via='screen')
    conn.commit()
    _tell(p, res, True)
    return {'result': 'undone', 'now': res['old']}


@pages.route('/ma-desk-ui.js')
def ma_desk_ui_js():
    with open(os.path.join(ROOT, 'ma-desk-ui.js'), encoding='utf-8') as fh:
        return Response(fh.read(), mimetype='application/javascript', headers={'Cache-Control': 'no-cache'})
