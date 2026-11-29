"""
Interview Coordination — candidate profile tab + Team Chat card  (Nov 2026)

A recruiter fills in SEVERAL possible interview dates & times for a candidate
(the candidate's / client's availability). Saving them:

  1. moves the candidate to "Interview Inprocess" (if not there already),
  2. sends a Team Chat message (a DM) to the concerned recruiter(s) with a live
     card <s:ID> that lists every slot with a "Lock" button,
  3. shows the same slots in the profile's "Interview Coordination" tab.

Anyone who can see the candidate can LOCK one slot (in the tab or in the chat
card). Locking books a real interview (the `interviews` table — so it shows in
Interviews, Tasks, reports) and releases the other slots of that request.

If the interview does not happen at the locked time, the MAIN recruiter (the
job's primary recruiter, or a company admin) can CANCEL the slot — the booked
interview is marked cancelled, not deleted — and add a new set of slots.

Concerned recruiter = who sourced the candidate, the job's primary recruiter
and the job's other assigned recruiters (never the person who filled the slots).
If that leaves nobody, the company admins are told.

Tables (additive): interview_avail (one request), interview_avail_slots (its
date-times), interview_avail_msgs (the chat messages that carry the card).

Routes:
  GET  /api/candidates/<cid>/interview-coord
  POST /api/candidates/<cid>/interview-coord    {slots:[ 'YYYY-MM-DDTHH:MM', ...], round_name, mode, note, notify:[uid]}
  POST /api/interview-coord/slots/<sid>/lock
  POST /api/interview-coord/slots/<sid>/cancel  {reason}
"""

import re
import json
import datetime

from flask import Blueprint, request, jsonify

from modules import register_migration
from modules.shared import get_db, ts, effective_company_id, real_user_id, login_required, _core

bp = Blueprint('interview_coord', __name__, url_prefix='/api')

STAGE = 'Interview Inprocess'
MAX_SLOTS = 12
_DT = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$')
# A candidate already past interviews is never pulled back by a new slot.
_NO_MOVE = re.compile(r'(offer|joined|placed|selected)', re.I)
FREELANCER_ROLE = 'freelancer_sourcer'


@register_migration
def _migrate(conn):
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS interview_avail (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL,
        candidate_id INTEGER NOT NULL,
        mandate_id INTEGER DEFAULT 0,
        round_name TEXT DEFAULT '',
        mode TEXT DEFAULT '',
        note TEXT DEFAULT '',
        status TEXT DEFAULT 'open',          -- open | locked | cancelled
        created_by INTEGER DEFAULT 0,
        created_at TEXT DEFAULT '',
        recipients TEXT DEFAULT '[]'
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS interview_avail_slots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        avail_id INTEGER NOT NULL,
        company_id INTEGER NOT NULL,
        slot_at TEXT NOT NULL,
        status TEXT DEFAULT 'open',          -- open | locked | released | cancelled
        locked_by INTEGER DEFAULT 0,
        locked_at TEXT DEFAULT '',
        interview_id INTEGER DEFAULT 0,
        cancelled_by INTEGER DEFAULT 0,
        cancelled_at TEXT DEFAULT '',
        cancel_reason TEXT DEFAULT ''
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS interview_avail_msgs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        avail_id INTEGER NOT NULL,
        company_id INTEGER NOT NULL,
        channel_id INTEGER NOT NULL,
        message_id INTEGER NOT NULL
    )''')
    for sql in ('CREATE INDEX IF NOT EXISTS idx_iva_cand ON interview_avail(company_id, candidate_id)',
                'CREATE INDEX IF NOT EXISTS idx_ivas_avail ON interview_avail_slots(avail_id)',
                'CREATE INDEX IF NOT EXISTS idx_ivam_avail ON interview_avail_msgs(avail_id)'):
        c.execute(sql)


# ══════════════════════════════════════════════════════════════════════════
#  helpers
# ══════════════════════════════════════════════════════════════════════════
def _err(msg, code=400):
    return jsonify({'ok': False, 'error': msg}), code


def _me():
    return int(real_user_id() or 0), int(effective_company_id() or 0)


def _is_admin():
    try:
        return bool(_core().is_company_admin())
    except Exception:
        return False


def _can_see(conn, cand_id, write=False):
    core = _core()
    if not core._tenant_owns_candidate(conn, cand_id):
        return False
    try:
        from modules.access import can_see_candidate
        return bool(can_see_candidate(conn, cand_id, write=write))
    except Exception:
        return True


def _users(conn, cid):
    rows = conn.execute(
        "SELECT id, COALESCE(NULLIF(display_name,''), username) AS name, COALESCE(is_company_admin,0) AS adm, role "
        "FROM users WHERE company_id=? AND COALESCE(status,'approved')='approved' AND COALESCE(role,'user')!=?",
        (cid, FREELANCER_ROLE)).fetchall()
    return {r['id']: dict(r) for r in rows}


def _primary(conn, mandate_id, cid):
    if not mandate_id:
        return 0
    r = conn.execute('SELECT assigned_user_id FROM mandates WHERE id=? AND owner_id=?', (mandate_id, cid)).fetchone()
    return int((r['assigned_user_id'] if r else 0) or 0)


def concerned_recruiters(conn, cid, cand_id, exclude=0):
    """Who should hear about these slots (user ids, best first)."""
    users = _users(conn, cid)
    c = conn.execute('SELECT mandate_id, COALESCE(sourced_by,0) AS sb FROM candidates WHERE id=? AND owner_id=?',
                     (cand_id, cid)).fetchone()
    if not c:
        return []
    out = []

    def add(u):
        u = int(u or 0)
        if u and u != exclude and u in users and u not in out:
            out.append(u)
    add(c['sb'])
    add(_primary(conn, c['mandate_id'], cid))
    try:
        for r in conn.execute('SELECT user_id FROM mandate_assignees WHERE mandate_id=? AND is_active=1 '
                              'ORDER BY is_primary DESC, id', (c['mandate_id'],)).fetchall():
            add(r['user_id'])
    except Exception:
        pass
    if not out:
        for u in sorted(users.values(), key=lambda x: (-int(x['adm'] or 0), x['id'])):
            if u['adm'] or u['role'] == 'admin':
                add(u['id'])
    return out


def is_main_recruiter(conn, cid, uid, mandate_id):
    """Cancel needs the main recruiter: the job's primary recruiter or an admin."""
    if _is_admin():
        return True
    return bool(uid) and uid == _primary(conn, mandate_id, cid)


def _nice(dt):
    try:
        return datetime.datetime.fromisoformat(dt).strftime('%a %d %b %Y, %I:%M %p')
    except Exception:
        return dt or ''


def _uname(conn, uid):
    if not uid:
        return ''
    r = conn.execute("SELECT COALESCE(NULLIF(display_name,''), username) AS n FROM users WHERE id=?", (uid,)).fetchone()
    return r['n'] if r else ''


def _move_stage(conn, cand_id, why):
    r = conn.execute('SELECT stage FROM candidates WHERE id=?', (cand_id,)).fetchone()
    cur = (r['stage'] if r else '') or ''
    if cur == STAGE or _NO_MOVE.search(cur):
        return False
    conn.execute('UPDATE candidates SET stage=?, updated_at=? WHERE id=?', (STAGE, ts(), cand_id))
    conn.execute('INSERT INTO stage_history (candidate_id,from_stage,to_stage,note,created_at) VALUES (?,?,?,?,?)',
                 (cand_id, cur, STAGE, why, ts()))
    return True


def serialize(conn, cid, avail_row, uid=None):
    """One request with its slots, as THIS viewer may act on it."""
    a = dict(avail_row)
    if uid is None:
        uid = int(real_user_id() or 0)
    slots = []
    for s in conn.execute('SELECT * FROM interview_avail_slots WHERE avail_id=? ORDER BY slot_at, id', (a['id'],)).fetchall():
        d = dict(s)
        d['nice'] = _nice(d['slot_at'])
        d['locked_by_name'] = _uname(conn, d.get('locked_by'))
        d['cancelled_by_name'] = _uname(conn, d.get('cancelled_by'))
        slots.append(d)
    a['slots'] = slots
    a['created_by_name'] = _uname(conn, a.get('created_by'))
    try:
        a['recipients'] = [{'id': u, 'name': _uname(conn, u)} for u in json.loads(a.get('recipients') or '[]')]
    except Exception:
        a['recipients'] = []
    a['can_lock'] = a['status'] == 'open' and any(s['status'] == 'open' for s in slots)
    a['can_cancel'] = is_main_recruiter(conn, cid, uid, a.get('mandate_id'))
    return a


def ref_card(conn, cid, avail_id):
    """Team Chat card for <s:ID> (modules/team_chat._refs)."""
    r = conn.execute('SELECT a.*, c.name AS cand_name, c.stage AS cand_stage FROM interview_avail a '
                     'JOIN candidates c ON c.id=a.candidate_id WHERE a.id=? AND a.company_id=?',
                     (avail_id, cid)).fetchone()
    if not r:
        return {'kind': 's', 'id': avail_id, 'missing': True}
    if not _can_see(conn, r['candidate_id']):
        return {'kind': 's', 'id': avail_id, 'restricted': True}
    d = serialize(conn, cid, r)
    keep = ('id', 'candidate_id', 'mandate_id', 'round_name', 'mode', 'note', 'status', 'slots',
            'created_by_name', 'can_lock', 'can_cancel', 'cand_name', 'cand_stage')
    out = {k: d.get(k) for k in keep}
    out['kind'] = 's'
    return out


def _bump_msgs(conn, avail_id):
    """Make every chat card for this request refresh on the next poll."""
    try:
        from modules.team_chat import next_rev
        for m in conn.execute('SELECT message_id FROM interview_avail_msgs WHERE avail_id=?', (avail_id,)).fetchall():
            conn.execute('UPDATE chat_messages SET rev=? WHERE id=?', (next_rev(), m['message_id']))
    except Exception:
        pass


def _chat_reply(conn, cid, uid, avail_id, body):
    """A thread reply under each chat message that carries this request."""
    try:
        from modules import team_chat
        for m in conn.execute('SELECT channel_id, message_id FROM interview_avail_msgs WHERE avail_id=?',
                              (avail_id,)).fetchall():
            ch = conn.execute('SELECT * FROM chat_channels WHERE id=? AND company_id=?', (m['channel_id'], cid)).fetchone()
            if ch:
                team_chat._post(conn, ch, uid, cid, body, m['message_id'])
    except Exception as e:
        print('[interview_coord] chat reply failed:', e)


def _notify_chat(conn, cid, uid, avail_id, cand_id, to_users, round_name, slots):
    """DM each concerned recruiter a message with the live slot card."""
    sent = []
    try:
        from modules import team_chat
    except Exception:
        return sent
    lines = '\n'.join('• ' + _nice(s) for s in slots)
    for to in to_users:
        try:
            key = '%d:%d' % (min(uid, to), max(uid, to))
            r = conn.execute("SELECT id FROM chat_channels WHERE company_id=? AND kind='dm' AND dm_key=?",
                             (cid, key)).fetchone()
            if r:
                chid = r['id']
            else:
                chid = conn.execute("INSERT INTO chat_channels (company_id, kind, name, dm_key, is_private, created_by, "
                                    "created_at) VALUES (?, 'dm', '', ?, 1, ?, ?)", (cid, key, uid, ts())).lastrowid
            for m in {uid, to}:
                conn.execute('INSERT OR IGNORE INTO chat_members (channel_id, company_id, user_id, joined_at) '
                             'VALUES (?,?,?,?)', (chid, cid, m, ts()))
            ch = conn.execute('SELECT * FROM chat_channels WHERE id=?', (chid,)).fetchone()
            body = ('📅 <@%d> interview availability for <c:%d> (%s):\n%s\nPlease **lock** one slot below. <s:%d>'
                    % (to, cand_id, round_name or 'Interview', lines, avail_id))
            msg, e = team_chat._post(conn, ch, uid, cid, body, 0)
            if msg:
                conn.execute('INSERT INTO interview_avail_msgs (avail_id, company_id, channel_id, message_id) '
                             'VALUES (?,?,?,?)', (avail_id, cid, chid, msg['id']))
                sent.append(to)
        except Exception as e:
            print('[interview_coord] chat message failed:', e)
    conn.commit()
    return sent


def _log(cand_id, text):
    try:
        _core().log_candidate_event(cand_id, 'note', text)
    except Exception:
        pass


# ══════════════════════════════════════════════════════════════════════════
#  routes
# ══════════════════════════════════════════════════════════════════════════
@bp.route('/candidates/<int:cand_id>/interview-coord', methods=['GET'])
@login_required
def list_coord(cand_id):
    uid, cid = _me()
    conn = get_db()
    try:
        if not _can_see(conn, cand_id):
            return _err('Not found', 404)
        rows = conn.execute('SELECT * FROM interview_avail WHERE company_id=? AND candidate_id=? ORDER BY id DESC',
                            (cid, cand_id)).fetchall()
        c = conn.execute('SELECT mandate_id FROM candidates WHERE id=?', (cand_id,)).fetchone()
        users = _users(conn, cid)
        rec = concerned_recruiters(conn, cid, cand_id, exclude=uid)
        return jsonify({'ok': True, 'requests': [serialize(conn, cid, r, uid) for r in rows],
                        'can_cancel': is_main_recruiter(conn, cid, uid, c['mandate_id'] if c else 0),
                        'concerned': [{'id': u, 'name': users[u]['name']} for u in rec],
                        'team': sorted([{'id': u['id'], 'name': u['name']} for u in users.values() if u['id'] != uid],
                                       key=lambda x: (x['name'] or '').lower())})
    finally:
        conn.close()


@bp.route('/candidates/<int:cand_id>/interview-coord', methods=['POST'])
@login_required
def create_coord(cand_id):
    uid, cid = _me()
    d = request.get_json(silent=True) or {}
    raw = d.get('slots') or []
    if not isinstance(raw, list):
        return _err('Add at least one date & time.')
    slots = []
    for s in raw:
        s = str(s or '').strip()[:16]
        if not s:
            continue
        if not _DT.match(s):
            return _err('Each slot needs a date and a time.')
        try:
            datetime.datetime.fromisoformat(s)
        except ValueError:
            return _err('“%s” is not a valid date & time.' % s)
        if s not in slots:
            slots.append(s)
    if not slots:
        return _err('Add at least one date & time.')
    if len(slots) > MAX_SLOTS:
        return _err('Up to %d slots at a time.' % MAX_SLOTS)
    slots.sort()
    round_name = str(d.get('round_name') or 'Interview').strip()[:80] or 'Interview'
    mode = str(d.get('mode') or '').strip()[:40]
    note = str(d.get('note') or '').strip()[:500]

    conn = get_db()
    try:
        if not _can_see(conn, cand_id, write=True):
            return _err('Not found', 404)
        c = conn.execute('SELECT mandate_id, name FROM candidates WHERE id=?', (cand_id,)).fetchone()
        users = _users(conn, cid)
        notify = d.get('notify')
        if isinstance(notify, list) and notify:
            to = []
            for u in notify:
                try:
                    u = int(u)
                except (TypeError, ValueError):
                    continue
                if u in users and u != uid and u not in to:
                    to.append(u)
        else:
            to = concerned_recruiters(conn, cid, cand_id, exclude=uid)
        cur = conn.execute('INSERT INTO interview_avail (company_id, candidate_id, mandate_id, round_name, mode, note, '
                           'status, created_by, created_at, recipients) VALUES (?,?,?,?,?,?,?,?,?,?)',
                           (cid, cand_id, c['mandate_id'] or 0, round_name, mode, note, 'open', uid, ts(), json.dumps(to)))
        aid = cur.lastrowid
        for s in slots:
            conn.execute('INSERT INTO interview_avail_slots (avail_id, company_id, slot_at, status) VALUES (?,?,?,?)',
                         (aid, cid, s, 'open'))
        moved = _move_stage(conn, cand_id, '%s: interview slots added' % round_name)
        conn.commit()
        sent = _notify_chat(conn, cid, uid, aid, cand_id, to, round_name, slots)
        _log(cand_id, 'Interview availability added — %s: %s' % (round_name, '; '.join(_nice(s) for s in slots))
             + (' · sent to ' + ', '.join(users[u]['name'] for u in sent) if sent else ''))
        row = conn.execute('SELECT * FROM interview_avail WHERE id=?', (aid,)).fetchone()
        return jsonify({'ok': True, 'id': aid, 'request': serialize(conn, cid, row, uid), 'stage_moved': moved,
                        'stage': STAGE if moved else None,
                        'sent_to': [{'id': u, 'name': users[u]['name']} for u in sent]})
    finally:
        conn.close()


def _slot(conn, cid, sid):
    return conn.execute('SELECT s.*, a.candidate_id, a.mandate_id, a.round_name, a.mode, a.status AS a_status, '
                        'a.id AS a_id FROM interview_avail_slots s JOIN interview_avail a ON a.id=s.avail_id '
                        'WHERE s.id=? AND s.company_id=?', (sid, cid)).fetchone()


@bp.route('/interview-coord/slots/<int:sid>/lock', methods=['POST'])
@login_required
def lock_slot(sid):
    uid, cid = _me()
    conn = get_db()
    try:
        s = _slot(conn, cid, sid)
        if not s or not _can_see(conn, s['candidate_id'], write=True):
            return _err('Not found', 404)
        if s['status'] == 'locked':
            return _err('This slot is already locked.')
        if s['status'] != 'open' or s['a_status'] != 'open':
            return _err('This slot is no longer open. Add new slots if needed.')
        # Book the real interview (same columns as POST /api/candidates/<cid>/interviews)
        iid = conn.execute(
            'INSERT INTO interviews (candidate_id,mandate_id,owner_id,round_name,mode,location,interviewer,'
            'scheduled_at,status,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)',
            (s['candidate_id'], s['mandate_id'], cid, s['round_name'] or 'Interview', s['mode'] or '', '', '',
             s['slot_at'], 'scheduled', ts())).lastrowid
        conn.execute("UPDATE interview_avail_slots SET status='locked', locked_by=?, locked_at=?, interview_id=? WHERE id=?",
                     (uid, ts(), iid, sid))
        conn.execute("UPDATE interview_avail_slots SET status='released' WHERE avail_id=? AND status='open'",
                     (s['a_id'],))
        conn.execute("UPDATE interview_avail SET status='locked' WHERE id=?", (s['a_id'],))
        _move_stage(conn, s['candidate_id'], '%s locked for %s' % (s['round_name'] or 'Interview', s['slot_at']))
        _bump_msgs(conn, s['a_id'])
        conn.commit()
        who = _uname(conn, uid)
        _chat_reply(conn, cid, uid, s['a_id'], '🔒 Locked: **%s** — %s. Interview booked in HireLab.'
                    % (_nice(s['slot_at']), s['round_name'] or 'Interview'))
        conn.commit()
        _log(s['candidate_id'], 'Interview slot locked by %s — %s: %s' % (who, s['round_name'] or 'Interview', _nice(s['slot_at'])))
        row = conn.execute('SELECT * FROM interview_avail WHERE id=?', (s['a_id'],)).fetchone()
        return jsonify({'ok': True, 'interview_id': iid, 'request': serialize(conn, cid, row, uid),
                        'card': ref_card(conn, cid, s['a_id'])})
    finally:
        conn.close()


@bp.route('/interview-coord/slots/<int:sid>/cancel', methods=['POST'])
@login_required
def cancel_slot(sid):
    uid, cid = _me()
    d = request.get_json(silent=True) or {}
    reason = str(d.get('reason') or '').strip()[:300]
    conn = get_db()
    try:
        s = _slot(conn, cid, sid)
        if not s or not _can_see(conn, s['candidate_id']):
            return _err('Not found', 404)
        if not is_main_recruiter(conn, cid, uid, s['mandate_id']):
            return _err('Only the main recruiter of this job (or an admin) can cancel a slot.', 403)
        if s['status'] in ('cancelled', 'released'):
            return _err('This slot is not active.')
        was_locked = s['status'] == 'locked'
        conn.execute("UPDATE interview_avail_slots SET status='cancelled', cancelled_by=?, cancelled_at=?, cancel_reason=? "
                     "WHERE id=?", (uid, ts(), reason, sid))
        if was_locked and s['interview_id']:
            # Keep the interview, only its status changes (same rule as /api/interviews/<id>/status).
            conn.execute("UPDATE interviews SET status='cancelled', cancelled_at=? WHERE id=? AND owner_id=?",
                         (ts(), s['interview_id'], cid))
        left = conn.execute("SELECT COUNT(*) n FROM interview_avail_slots WHERE avail_id=? AND status='open'",
                            (s['a_id'],)).fetchone()['n']
        conn.execute('UPDATE interview_avail SET status=? WHERE id=?',
                     ('open' if (left and not was_locked) else 'cancelled', s['a_id']))
        _bump_msgs(conn, s['a_id'])
        conn.commit()
        _chat_reply(conn, cid, uid, s['a_id'], '❌ Slot cancelled: **%s**%s%s'
                    % (_nice(s['slot_at']), (' — ' + reason) if reason else '',
                       '. New slots will follow.' if was_locked or not left else ''))
        conn.commit()
        _log(s['candidate_id'], 'Interview slot cancelled — %s: %s%s'
             % (s['round_name'] or 'Interview', _nice(s['slot_at']), (' (' + reason + ')') if reason else ''))
        row = conn.execute('SELECT * FROM interview_avail WHERE id=?', (s['a_id'],)).fetchone()
        return jsonify({'ok': True, 'request': serialize(conn, cid, row, uid), 'card': ref_card(conn, cid, s['a_id'])})
    finally:
        conn.close()
