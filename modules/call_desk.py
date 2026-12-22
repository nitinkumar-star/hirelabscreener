"""
Call Desk — who sources, who calls, and calls that cannot be forgotten  (Dec 2026)

Phase 1 of RECRUITER_FLOW_PLAN.md. Three people work one position:

  Owner    the primary recruiter (mandates.assigned_user_id). Picks the others.
  Sourcer  finds profiles (often through Claude). May also pick the caller.
  Caller   speaks to the candidate. Gets a call list with deadlines.

How a call gets on a caller's list
  first       a profile lands on a position that has a caller
  interested  the candidate reaches "Interested" and nobody has called since
  scheduled   someone fixed a time / the last call ended "call back" / "no answer"

A call has ONE open row per candidate + position (unique index), and it only
closes with a result. Missed deadlines go to the caller first, then to the
position owner and the company admins.

Changing the caller
  - one candidate, one position, or everything a caller has (handover).
  - open calls move along with their history; a call that is already late gets a
    fresh deadline so the new caller does not start with someone else's misses.
  - a sourcer can only change the caller until the candidate has been contacted;
    after that it is the owner's or an admin's decision.

Tables: call_mandate (default caller per position), call_assign (a different
caller for one candidate), call_tasks (the calls), call_moves (who changed what).
mandate_assignees gets is_sourcer / is_caller / via_role; access itself is still
decided by mandate_assignees.is_active (modules/access.py).
"""

import datetime
import json
import os
import re
import sys
import threading
import time

from flask import Blueprint, Response, jsonify, redirect, request

from modules import register_migration
from modules.shared import (_core, effective_company_id, get_db, is_company_admin, log_activity,
                            login_required, real_user_id, ts)

bp = Blueprint('call_desk', __name__, url_prefix='/api')
pages = Blueprint('call_desk_pages', __name__)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FREELANCER_ROLE = 'freelancer_sourcer'
NEW_STAGES = ('Screening', 'Not Contacted')
EARLY_STAGES = ('', 'Screening', 'Not Contacted', 'Called', 'Follow Up 1', 'Follow Up 2')
# Stages that end the need for a call. The candidate said no, or is past us.
CLOSED_STAGES = ('Not Interested', 'Not Suitable', 'Screened-Out', 'Client Rejected on Paper',
                 'Client Rejected After Interview', 'Placed', 'Joined', 'Central DB')
_LATE_STAGE = re.compile(r'(offer|joined|placed|selected)', re.I)

# key -> (label, stage to move to, note required, asks for a time)
OUTCOMES = {
    'interested':     ('Interested', 'Interested', False, False),
    'call_back':      ('Call back later', '', False, True),
    'no_answer':      ('No answer', '', False, False),
    'not_interested': ('Not interested', 'Not Interested', True, False),
    'not_suitable':   ('Not suitable', 'Not Suitable', True, False),
    'wrong_number':   ('Wrong number', '', False, False),
}
DEFAULTS = {'sla_hours': 4, 'retry_hours': 3, 'max_tries': 3, 'day_start': 10, 'day_end': 19,
            'sunday_off': True, 'grace_min': 15, 'escalate_min': 60}
LIMITS = {'sla_hours': (1, 72), 'retry_hours': (1, 48), 'max_tries': (1, 10), 'day_start': (6, 14),
          'day_end': (15, 23), 'grace_min': (0, 120), 'escalate_min': (15, 1440)}
_DT = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$')
WARN_MIN = 10          # heads-up before a fixed time
TICK_SECONDS = 60


# ══════════════════════════════════════════════════════════════════════════
#  MIGRATION (additive)
# ══════════════════════════════════════════════════════════════════════════
@register_migration
def migrate(conn):
    c = conn.cursor()
    have = {r[1] for r in c.execute('PRAGMA table_info(mandate_assignees)')}
    for col in ('is_sourcer', 'is_caller', 'via_role'):
        if have and col not in have:
            c.execute(f'ALTER TABLE mandate_assignees ADD COLUMN {col} INTEGER DEFAULT 0')
    c.execute('''CREATE TABLE IF NOT EXISTS call_mandate (
        mandate_id INTEGER PRIMARY KEY,
        company_id INTEGER NOT NULL,
        caller_id INTEGER DEFAULT 0,          -- default caller of the position
        since TEXT DEFAULT '',                -- profiles that arrive from here on get a call
        set_by INTEGER DEFAULT 0,
        set_at TEXT DEFAULT ''
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS call_assign (
        candidate_id INTEGER NOT NULL,
        mandate_id INTEGER NOT NULL,
        company_id INTEGER NOT NULL,
        caller_id INTEGER NOT NULL,
        set_by INTEGER DEFAULT 0,
        set_at TEXT DEFAULT '',
        PRIMARY KEY (candidate_id, mandate_id)
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS call_tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL,
        candidate_id INTEGER NOT NULL,
        mandate_id INTEGER NOT NULL,
        caller_id INTEGER DEFAULT 0,          -- 0 = nobody can take it, owner is told
        kind TEXT DEFAULT 'first',            -- first | interested | scheduled
        note TEXT DEFAULT '',
        due_at TEXT NOT NULL,
        status TEXT DEFAULT 'open',           -- open | done | cancelled
        created_by INTEGER DEFAULT 0,         -- 0 = the system
        created_at TEXT DEFAULT '',
        outcome TEXT DEFAULT '',
        outcome_note TEXT DEFAULT '',
        done_by INTEGER DEFAULT 0,
        done_at TEXT DEFAULT '',
        was_late INTEGER DEFAULT 0,
        warned_at TEXT DEFAULT '',            -- 10-minute heads-up
        late_at TEXT DEFAULT '',              -- caller told it is late
        escalated_at TEXT DEFAULT '',         -- owner + admins told
        orphan_at TEXT DEFAULT ''             -- owner told nobody can take it
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS call_moves (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL,
        mandate_id INTEGER DEFAULT 0,
        candidate_id INTEGER DEFAULT 0,       -- 0 = the whole position
        from_user INTEGER DEFAULT 0,
        to_user INTEGER DEFAULT 0,
        moved_by INTEGER DEFAULT 0,
        open_calls INTEGER DEFAULT 0,
        created_at TEXT DEFAULT ''
    )''')
    for sql in (
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_ct_open ON call_tasks(candidate_id, mandate_id) WHERE status='open'",
        'CREATE INDEX IF NOT EXISTS idx_ct_caller ON call_tasks(company_id, caller_id, status, due_at)',
        'CREATE INDEX IF NOT EXISTS idx_ct_cand ON call_tasks(candidate_id, mandate_id)',
        'CREATE INDEX IF NOT EXISTS idx_ct_mandate ON call_tasks(mandate_id, status)',
        'CREATE INDEX IF NOT EXISTS idx_ct_done ON call_tasks(company_id, done_at)',
        'CREATE INDEX IF NOT EXISTS idx_cmv_cand ON call_moves(candidate_id, mandate_id)',
        'CREATE INDEX IF NOT EXISTS idx_cm_company ON call_mandate(company_id)',
        'CREATE INDEX IF NOT EXISTS idx_ca_mandate ON call_assign(mandate_id, caller_id)',
    ):
        c.execute(sql)


# ══════════════════════════════════════════════════════════════════════════
#  Small helpers
# ══════════════════════════════════════════════════════════════════════════
def _err(msg, code=400, **more):
    return jsonify(dict(more, ok=False, error=msg)), code


def _co():
    return int(effective_company_id() or 0)


def _uid():
    return int(real_user_id() or 0)


def _int(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _body():
    d = request.get_json(silent=True)
    return d if isinstance(d, dict) else {}


def _dt(s):
    return datetime.datetime.fromisoformat(str(s)[:19])


def _iso(d):
    return d.isoformat(timespec='seconds')


def _nice(s):
    try:
        return _dt(s).strftime('%d %b, %I:%M %p').lstrip('0')
    except Exception:
        return str(s or '')


def _marks(seq):
    return ','.join('?' * len(seq))


def _parse_due(v, now):
    """'YYYY-MM-DDTHH:MM' in India time, in the future and within 90 days."""
    v = str(v or '').strip()
    if not _DT.match(v):
        raise ValueError('Pick a date and time for the call.')
    try:
        d = _dt(v)
    except ValueError:
        raise ValueError('Pick a valid date and time for the call.')
    if d <= _dt(now):
        raise ValueError('The call time must be in the future.')
    if d > _dt(now) + datetime.timedelta(days=90):
        raise ValueError('The call time is too far ahead (90 days at most).')
    return _iso(d)


def get_cfg(conn, co):
    cfg = dict(DEFAULTS)
    try:
        r = conn.execute("SELECT value FROM tenant_settings WHERE company_id=? AND key='call_desk'", (co,)).fetchone()
        saved = json.loads(r['value']) if r and r['value'] else {}
        for k in DEFAULTS:
            if k in saved:
                cfg[k] = saved[k]
    except Exception:
        pass
    return cfg


def add_work_hours(start, hours, cfg):
    """`hours` working hours after `start`: a profile added at 6 PM is due next morning."""
    d = start.replace(microsecond=0)
    left = datetime.timedelta(hours=float(hours))
    for _ in range(400):
        day0 = d.replace(hour=0, minute=0, second=0)
        opens = day0 + datetime.timedelta(hours=cfg['day_start'])
        closes = day0 + datetime.timedelta(hours=cfg['day_end'])
        off = cfg['sunday_off'] and d.weekday() == 6
        if off or d >= closes:
            d = day0 + datetime.timedelta(days=1, hours=cfg['day_start'])
            continue
        d = max(d, opens)
        if d + left <= closes:
            return d + left
        left -= closes - d
        d = day0 + datetime.timedelta(days=1, hours=cfg['day_start'])
    return d


def _team(conn, co):
    """{id: {id, name, admin}} — everyone who can source or call for this company."""
    return {r['id']: {'id': r['id'], 'name': r['n'], 'admin': bool(r['a'])} for r in conn.execute(
        "SELECT id, COALESCE(NULLIF(display_name,''), username) AS n, COALESCE(is_company_admin,0) AS a FROM users "
        "WHERE company_id=? AND COALESCE(status,'approved')='approved' AND COALESCE(role,'user')!=? "
        "ORDER BY n COLLATE NOCASE", (co, FREELANCER_ROLE))}


def _names(conn, ids):
    ids = [i for i in {_int(x) for x in ids} if i]
    if not ids:
        return {}
    return {r['id']: r['n'] for r in conn.execute(
        f"SELECT id, COALESCE(NULLIF(display_name,''), username) AS n FROM users WHERE id IN ({_marks(ids)})", ids)}


def _mandate(conn, mid, co):
    return conn.execute("SELECT id, role, client, status, COALESCE(assigned_user_id,0) AS owner_uid FROM mandates "
                        "WHERE id=? AND owner_id=? AND COALESCE(status,'')!='central'", (mid, co)).fetchone()


def _candidate(conn, cid, co):
    return conn.execute('SELECT * FROM candidates WHERE id=? AND owner_id=?', (cid, co)).fetchone()


def _roles(conn, mid, uid):
    r = conn.execute('SELECT is_primary, COALESCE(is_sourcer,0) AS s, COALESCE(is_caller,0) AS k FROM mandate_assignees '
                     'WHERE mandate_id=? AND user_id=? AND is_active=1', (mid, uid)).fetchone()
    return (bool(r['is_primary']), bool(r['s']), bool(r['k'])) if r else (False, False, False)


def _rights(conn, m):
    """What the signed-in user may do on this position."""
    uid = _uid()
    _, sourcer, caller = _roles(conn, m['id'], uid)
    manage = bool(is_company_admin()) or (uid and uid == m['owner_uid'])
    return {'manage': bool(manage), 'set_caller': bool(manage or sourcer), 'sourcer': sourcer, 'caller': caller}


def _notify(conn, co, uids, kind, title, lines, cand=0, mid=0, actor=0):
    from modules.notifications import _create
    name = _names(conn, [actor]).get(actor, '') if actor else 'Call Desk'
    for u in dict.fromkeys(_int(x) for x in uids):
        if u and u != actor:
            _create(conn, co, u, kind, title, lines, cand, mid, actor, name)


def _admins(conn, co):
    return [r['id'] for r in conn.execute("SELECT id FROM users WHERE company_id=? AND COALESCE(is_company_admin,0)=1 "
                                          "AND COALESCE(status,'approved')='approved'", (co,))]


def _give_role(conn, co, mid, uid, col, actor):
    """Put a user on the position with a role. Someone who was not on it before is
    marked via_role, so dropping the role later also drops their access."""
    now = ts()
    r = conn.execute('SELECT is_active FROM mandate_assignees WHERE mandate_id=? AND user_id=?', (mid, uid)).fetchone()
    if not r:
        conn.execute('INSERT INTO mandate_assignees (company_id, mandate_id, user_id, is_primary, added_by, added_at, '
                     f'is_active, {col}, via_role) VALUES (?,?,?,0,?,?,1,1,1)', (co, mid, uid, actor, now))
        return True
    if not r['is_active']:
        conn.execute('UPDATE mandate_assignees SET is_active=1, is_sourcer=0, is_caller=0, via_role=1, added_by=?, '
                     'added_at=? WHERE mandate_id=? AND user_id=?', (actor, now, mid, uid))
    conn.execute(f'UPDATE mandate_assignees SET {col}=1 WHERE mandate_id=? AND user_id=?', (mid, uid))
    return not r['is_active']


def _drop_role(conn, mid, uid, col, force=False):
    conn.execute(f'UPDATE mandate_assignees SET {col}=0 WHERE mandate_id=? AND user_id=?', (mid, uid))
    conn.execute('UPDATE mandate_assignees SET is_active=0 WHERE mandate_id=? AND user_id=? AND is_primary=0 '
                 'AND COALESCE(is_sourcer,0)=0 AND COALESCE(is_caller,0)=0'
                 + ('' if force else ' AND COALESCE(via_role,0)=1'), (mid, uid))


def _usable(conn, co, mid, uid):
    """Can this user still take calls on this position?"""
    if not uid:
        return False
    return bool(conn.execute(
        "SELECT 1 FROM users u WHERE u.id=? AND u.company_id=? AND COALESCE(u.status,'approved')='approved' "
        "AND COALESCE(u.role,'user')!=? AND (COALESCE(u.is_company_admin,0)=1 OR EXISTS (SELECT 1 FROM mandate_assignees a "
        "WHERE a.mandate_id=? AND a.user_id=u.id AND a.is_active=1))", (uid, co, FREELANCER_ROLE, mid)).fetchone())


def caller_for(conn, co, cid, mid):
    """The caller of one candidate: their own, else the position's default. 0 = nobody."""
    r = conn.execute('SELECT caller_id FROM call_assign WHERE candidate_id=? AND mandate_id=?', (cid, mid)).fetchone()
    if r and _usable(conn, co, mid, r['caller_id']):
        return _int(r['caller_id'])
    r = conn.execute('SELECT caller_id FROM call_mandate WHERE mandate_id=?', (mid,)).fetchone()
    return _int(r['caller_id']) if r and _usable(conn, co, mid, r['caller_id']) else 0


def contacted(conn, cid, mid):
    """Has anyone on our side already reached out to this candidate about this position?"""
    r = conn.execute("SELECT COALESCE(msg1_sent_at,'') AS m FROM candidates WHERE id=?", (cid,)).fetchone()
    if r and r['m']:
        return True
    if conn.execute("SELECT 1 FROM call_tasks WHERE candidate_id=? AND mandate_id=? AND status='done' LIMIT 1",
                    (cid, mid)).fetchone():
        return True
    try:
        return bool(conn.execute("SELECT 1 FROM wa_messages w JOIN wa_conversations v ON v.id=w.conversation_id "
                                 "WHERE v.candidate_id=? AND COALESCE(v.mandate_id,0) IN (0,?) AND w.direction='outbound' "
                                 "AND COALESCE(w.status,'')!='failed' "
                                 "LIMIT 1", (cid, mid)).fetchone())
    except Exception:
        return False


def sourcer_of(conn, cid):
    """Who added this profile: the user stamped on its first stage row."""
    try:
        r = conn.execute('SELECT COALESCE(actor_id,0) AS a FROM stage_history WHERE candidate_id=? ORDER BY id LIMIT 1',
                         (cid,)).fetchone()
        return _int(r['a']) if r else 0
    except Exception:
        return 0


def _new_task(conn, co, cid, mid, caller, kind, due, note='', by=0):
    """Open a call. The unique index keeps it to one open call per candidate + position."""
    cur = conn.execute('INSERT OR IGNORE INTO call_tasks (company_id, candidate_id, mandate_id, caller_id, kind, note, '
                       'due_at, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)',
                       (co, cid, mid, caller, kind, (note or '')[:500], due, by, ts()))
    return cur.rowcount > 0


def _hand_calls(conn, where, params, to, cfg):
    """Move open calls to another caller. Late ones get a fresh deadline."""
    now = ts()
    fresh = _iso(add_work_hours(_dt(now), cfg['sla_hours'], cfg))
    n = conn.execute("UPDATE call_tasks SET caller_id=?, due_at=CASE WHEN due_at<=? THEN ? ELSE due_at END, "
                     f"warned_at='', late_at='', escalated_at='', orphan_at='' WHERE status='open' AND {where}",
                     [to, now, fresh] + list(params)).rowcount
    return n


def _log_move(conn, co, mid, cid, frm, to, n):
    conn.execute('INSERT INTO call_moves (company_id, mandate_id, candidate_id, from_user, to_user, moved_by, open_calls, '
                 'created_at) VALUES (?,?,?,?,?,?,?,?)', (co, mid, cid, frm, to, _uid(), n, ts()))


# ══════════════════════════════════════════════════════════════════════════
#  Keeping the call list true (runs every minute and when a list is opened)
# ══════════════════════════════════════════════════════════════════════════
_ACTIVE_M = "COALESCE(NULLIF(m.status,''),'active')='active'"


def sync(conn, co):
    """Create the calls that are due to exist, drop those no longer needed, and
    re-home calls whose caller can no longer take them. Idempotent."""
    now = ts()
    cfg = get_cfg(conn, co)
    made = 0

    # 1) no longer needed: candidate gone, moved to another position, or closed
    # (read first: this runs often and must not take the write lock for nothing)
    for r in conn.execute(
            "SELECT t.id FROM call_tasks t WHERE t.company_id=? AND t.status='open' "
            "AND NOT EXISTS (SELECT 1 FROM candidates c WHERE c.id=t.candidate_id AND c.mandate_id=t.mandate_id "
            f"AND COALESCE(c.stage,'') NOT IN ({_marks(CLOSED_STAGES)}))", [co] + list(CLOSED_STAGES)).fetchall():
        conn.execute("UPDATE call_tasks SET status='cancelled', done_at=?, outcome_note='No longer needed' "
                     "WHERE id=? AND status='open'", (now, r['id']))

    base = ("FROM candidates c JOIN mandates m ON m.id=c.mandate_id AND m.owner_id=c.owner_id "
            "LEFT JOIN call_mandate cm ON cm.mandate_id=c.mandate_id "
            "LEFT JOIN call_assign ca ON ca.candidate_id=c.id AND ca.mandate_id=c.mandate_id "
            f"WHERE c.owner_id=? AND {_ACTIVE_M} AND (COALESCE(cm.caller_id,0)>0 OR ca.caller_id IS NOT NULL) ")
    since = "COALESCE(cm.since, ca.set_at)"

    # 2) new profiles
    rows = conn.execute(
        f"SELECT c.id, c.mandate_id {base} AND c.stage IN ({_marks(NEW_STAGES)}) "
        "AND NOT EXISTS (SELECT 1 FROM call_tasks t WHERE t.candidate_id=c.id AND t.mandate_id=c.mandate_id) "
        f"AND (COALESCE(c.created_at,'')>={since} OR EXISTS (SELECT 1 FROM stage_history h WHERE h.candidate_id=c.id "
        f"AND h.created_at>={since})) LIMIT 2000", [co] + list(NEW_STAGES)).fetchall()
    jobs = [(r['id'], r['mandate_id'], 'first') for r in rows]

    # 3) became interested and nobody has called since
    rows = conn.execute(
        "SELECT * FROM (SELECT c.id, c.mandate_id, " + since + " AS since, (SELECT MAX(h.created_at) FROM stage_history h "
        "WHERE h.candidate_id=c.id AND h.to_stage='Interested' AND COALESCE(h.from_stage,'')!='Interested') AS at "
        f"{base} AND c.stage='Interested') q WHERE q.at IS NOT NULL AND q.at>=q.since AND NOT EXISTS (SELECT 1 FROM call_tasks t "
        "WHERE t.candidate_id=q.id AND t.mandate_id=q.mandate_id AND (t.status='open' OR t.created_at>=q.at OR t.done_at>=q.at)) "
        "LIMIT 2000", (co,)).fetchall()
    jobs += [(r['id'], r['mandate_id'], 'interested') for r in rows]

    due = _iso(add_work_hours(_dt(now), cfg['sla_hours'], cfg))
    for cid, mid, kind in jobs:
        made += _new_task(conn, co, cid, mid, caller_for(conn, co, cid, mid), kind, due)

    # 4) the caller left, was removed, or never existed
    for t in conn.execute("SELECT id, candidate_id, mandate_id, caller_id FROM call_tasks WHERE company_id=? AND status='open'",
                          (co,)).fetchall():
        if _usable(conn, co, t['mandate_id'], t['caller_id']):
            continue
        new = caller_for(conn, co, t['candidate_id'], t['mandate_id'])
        if new != _int(t['caller_id']):
            _hand_calls(conn, 'id=?', [t['id']], new, cfg)
    conn.commit()
    return made


def alerts(conn, co):
    """Heads-up, late, then escalation. Each step is claimed once per call."""
    now = ts()
    cfg = get_cfg(conn, co)
    nd = _dt(now)
    late_before = _iso(nd - datetime.timedelta(minutes=cfg['grace_min']))
    esc_before = _iso(nd - datetime.timedelta(minutes=max(cfg['escalate_min'], cfg['grace_min'])))
    soon = _iso(nd + datetime.timedelta(minutes=WARN_MIN))
    sel = ("SELECT t.*, c.name AS cname, m.role AS mrole, m.client AS mclient, COALESCE(m.assigned_user_id,0) AS owner_uid "
           "FROM call_tasks t JOIN candidates c ON c.id=t.candidate_id JOIN mandates m ON m.id=t.mandate_id "
           f"WHERE t.company_id=? AND t.status='open' AND {_ACTIVE_M} ")

    def claim(t, col):
        return conn.execute(f"UPDATE call_tasks SET {col}=? WHERE id=? AND status='open' AND {col}=''",
                            (now, t['id'])).rowcount > 0

    def line(t):
        return f"{t['cname']} · {t['mrole']} · due {_nice(t['due_at'])}"

    sent = 0
    for t in conn.execute(sel + "AND t.kind='scheduled' AND t.warned_at='' AND t.caller_id>0 AND t.due_at>? AND t.due_at<=?",
                          (co, now, soon)).fetchall():
        if claim(t, 'warned_at'):
            _notify(conn, co, [t['caller_id']], 'call_due', f"Call {t['cname']} at {_dt(t['due_at']).strftime('%I:%M %p').lstrip('0')}",
                    [f"{t['mrole']} @ {t['mclient']}"], t['candidate_id'], t['mandate_id'])
            sent += 1

    groups = {}
    for t in conn.execute(sel + "AND t.late_at='' AND t.caller_id>0 AND t.due_at<=?", (co, late_before)).fetchall():
        if claim(t, 'late_at'):
            groups.setdefault(t['caller_id'], []).append(t)
    for uid, ts_ in groups.items():
        one = ts_[0] if len(ts_) == 1 else None
        _notify(conn, co, [uid], 'call_late', f"Late: call {one['cname']}" if one else f'{len(ts_)} calls are late',
                [line(t) for t in ts_], one['candidate_id'] if one else 0, one['mandate_id'] if one else 0)
        sent += 1

    groups = {}
    admins = None
    for t in conn.execute(sel + "AND t.escalated_at='' AND t.caller_id>0 AND t.due_at<=?", (co, esc_before)).fetchall():
        if claim(t, 'escalated_at'):
            admins = _admins(conn, co) if admins is None else admins
            for u in {t['owner_uid'], *admins} - {0, t['caller_id']}:
                groups.setdefault((u, t['caller_id']), []).append(t)
    names = _names(conn, [k[1] for k in groups])
    for (u, caller), ts_ in groups.items():
        n = len(ts_)
        _notify(conn, co, [u], 'call_missed', f"{names.get(caller, 'A caller')} missed {n} call{'' if n == 1 else 's'}",
                [line(t) for t in ts_], ts_[0]['candidate_id'] if n == 1 else 0, ts_[0]['mandate_id'] if n == 1 else 0)
        sent += 1

    groups = {}
    for t in conn.execute(sel + "AND t.caller_id=0 AND t.orphan_at=''", (co,)).fetchall():
        if claim(t, 'orphan_at'):
            admins = _admins(conn, co) if admins is None else admins
            for u in ({t['owner_uid']} if t['owner_uid'] else set(admins)):
                groups.setdefault((u, t['mandate_id']), []).append(t)
    for (u, mid), ts_ in groups.items():
        _notify(conn, co, [u], 'call_nocaller', f"No caller for {ts_[0]['mrole']}",
                [f"{len(ts_)} call{'' if len(ts_) == 1 else 's'} waiting. Pick a caller for this position."], 0, mid)
        sent += 1
    conn.commit()
    return sent


def run_once():
    conn = get_db()
    try:
        cos = [r[0] for r in conn.execute('SELECT company_id FROM call_mandate UNION SELECT company_id FROM call_assign '
                                          "UNION SELECT company_id FROM call_tasks WHERE status='open'")]
        for co in cos:
            try:
                sync(conn, co)
                alerts(conn, co)
            except Exception as e:
                conn.rollback()
                print(f'[call_desk] company {co}: {e}')
    finally:
        conn.close()


def _loop():
    time.sleep(50)
    while True:
        try:
            run_once()
        except Exception as e:
            print(f'[call_desk] loop error: {e}')
        time.sleep(TICK_SECONDS)


_started = False


def start_worker():
    global _started
    if _started or 'pytest' in sys.modules or os.environ.get('HIRELAB_NO_WORKERS'):
        return
    _started = True
    threading.Thread(target=_loop, daemon=True, name='call-desk').start()
    print('[call_desk] background thread started')


start_worker()


# ══════════════════════════════════════════════════════════════════════════
#  The team of one position
# ══════════════════════════════════════════════════════════════════════════
def _team_view(conn, co, m):
    team = _team(conn, co)
    rows = conn.execute('SELECT user_id, is_primary, COALESCE(is_sourcer,0) AS s, COALESCE(is_caller,0) AS k '
                        'FROM mandate_assignees WHERE mandate_id=? AND is_active=1', (m['id'],)).fetchall()
    cm = conn.execute('SELECT caller_id FROM call_mandate WHERE mandate_id=?', (m['id'],)).fetchone()
    default = _int(cm['caller_id']) if cm else 0
    open_calls = {r['caller_id']: r['n'] for r in conn.execute(
        "SELECT caller_id, COUNT(*) n FROM call_tasks WHERE mandate_id=? AND status='open' GROUP BY caller_id", (m['id'],))}
    names = _names(conn, [m['owner_uid'], default])
    return {
        'mandate_id': m['id'], 'role': m['role'], 'client': m['client'],
        'owner': {'id': m['owner_uid'], 'name': names.get(m['owner_uid'], '')},
        'sourcer_ids': [r['user_id'] for r in rows if r['s'] and r['user_id'] in team],
        'caller_ids': [r['user_id'] for r in rows if r['k'] and r['user_id'] in team],
        'default_caller_id': default if default in team else 0,
        'default_caller_name': names.get(default, '') if default in team else '',
        'open_calls': open_calls, 'team': list(team.values()), 'can': _rights(conn, m),
        'waiting': conn.execute(
            f"SELECT COUNT(*) n FROM candidates c WHERE c.mandate_id=? AND c.stage IN ({_marks(NEW_STAGES)}) AND NOT EXISTS "
            "(SELECT 1 FROM call_tasks t WHERE t.candidate_id=c.id AND t.mandate_id=c.mandate_id)",
            [m['id']] + list(NEW_STAGES)).fetchone()['n'],
    }


def _set_default(conn, co, mid, caller, include_existing=False):
    """Default caller of a position. `since` is kept when only the person changes,
    so a new caller does not suddenly get every old profile, and nothing that
    arrived while the position had no caller is lost."""
    r = conn.execute('SELECT since FROM call_mandate WHERE mandate_id=?', (mid,)).fetchone()
    now = ts()
    since = '' if include_existing else (r['since'] if r else now)
    conn.execute('INSERT OR REPLACE INTO call_mandate (mandate_id, company_id, caller_id, since, set_by, set_at) '
                 'VALUES (?,?,?,?,?,?)', (mid, co, caller, since, _uid(), now))


def _pin_contacted(conn, co, mid, old):
    """Before the default changes for NEW candidates only: the ones the old caller
    already spoke to stay with them."""
    n = 0
    for r in conn.execute('SELECT id FROM candidates WHERE mandate_id=? AND owner_id=? AND id NOT IN '
                          '(SELECT candidate_id FROM call_assign WHERE mandate_id=?)', (mid, co, mid)).fetchall():
        if contacted(conn, r['id'], mid):
            conn.execute('INSERT OR IGNORE INTO call_assign (candidate_id, mandate_id, company_id, caller_id, set_by, set_at) '
                         'VALUES (?,?,?,?,?,?)', (r['id'], mid, co, old, _uid(), ts()))
            n += 1
    return n


@bp.route('/mandates/<int:mid>/call-team', methods=['GET'])
@login_required
def get_call_team(mid):
    conn = get_db()
    try:
        m = _mandate(conn, mid, _co())
        if not m:
            return _err('Position not found', 404)
        return jsonify(dict(_team_view(conn, _co(), m), ok=True))
    finally:
        conn.close()


@bp.route('/mandates/<int:mid>/call-team', methods=['PUT'])
@login_required
def put_call_team(mid):
    """Owner or admin: {sourcer_ids, caller_ids, default_caller_id, include_existing}."""
    d, co, me = _body(), _co(), _uid()
    conn = get_db()
    try:
        m = _mandate(conn, mid, co)
        if not m:
            return _err('Position not found', 404)
        if not _rights(conn, m)['manage']:
            return _err('Only the position owner or an admin can change this team.', 403)
        team = _team(conn, co)
        for k in ('sourcer_ids', 'caller_ids'):
            if not isinstance(d.get(k), list):
                return _err('Send the full list of sourcers and callers.')
        want = {'is_sourcer': list(dict.fromkeys(_int(x) for x in d['sourcer_ids']))[:50],
                'is_caller': list(dict.fromkeys(_int(x) for x in d['caller_ids']))[:50]}
        default = _int(d.get('default_caller_id'))
        if default and default not in want['is_caller']:
            want['is_caller'].append(default)
        if not default and want['is_caller']:
            default = want['is_caller'][0]
        if any(u not in team for u in want['is_sourcer'] + want['is_caller']):
            return _err('Everyone must be an active member of your company.')
        cfg = get_cfg(conn, co)
        before = _team_view(conn, co, m)
        had = {'is_sourcer': set(before['sourcer_ids']), 'is_caller': set(before['caller_ids'])}
        added = {}
        for col, label in (('is_sourcer', 'Sourcer'), ('is_caller', 'Caller')):
            for u in want[col]:
                _give_role(conn, co, mid, u, col, me)
                if u not in had[col]:
                    added.setdefault(u, []).append(label)
        old = before['default_caller_id']
        gone = had['is_caller'] - set(want['is_caller'])
        if old and default and old != default and old not in gone:
            _pin_contacted(conn, co, mid, old)
            _hand_calls(conn, 'mandate_id=? AND caller_id=? AND candidate_id NOT IN (SELECT candidate_id FROM call_assign '
                              'WHERE mandate_id=?)', [mid, old, mid], default, cfg)
        _set_default(conn, co, mid, default, bool(d.get('include_existing')))
        for u in gone:                                   # a removed caller leaves nothing behind
            conn.execute('DELETE FROM call_assign WHERE mandate_id=? AND caller_id=?', (mid, u))
            n = _hand_calls(conn, 'mandate_id=? AND caller_id=?', [mid, u], default, cfg)
            _log_move(conn, co, mid, 0, u, default, n)
            _drop_role(conn, mid, u, 'is_caller')
        for u in had['is_sourcer'] - set(want['is_sourcer']):
            _drop_role(conn, mid, u, 'is_sourcer')
        for u, labels in added.items():
            _notify(conn, co, [u], 'mandate_assigned', f"{' and '.join(labels)}: {m['role']}",
                    [f"{m['role']} @ {m['client']}"], 0, mid, me)
        conn.commit()
        sync(conn, co)
        out = _team_view(conn, co, m)
    finally:
        conn.close()
    log_activity('call_desk.team', f"{m['role']} @ {m['client']}: {len(out['sourcer_ids'])} sourcer(s), "
                 f"{len(out['caller_ids'])} caller(s)", entity_type='mandate', entity_id=mid)
    return jsonify(dict(out, ok=True))


@bp.route('/mandates/<int:mid>/call-team/caller', methods=['PUT'])
@login_required
def put_default_caller(mid):
    """Owner, admin or a sourcer of the position: {caller_id, include_existing}.
    New and not-yet-contacted candidates go to this caller; the rest stay."""
    d, co, me = _body(), _co(), _uid()
    caller = _int(d.get('caller_id'))
    conn = get_db()
    try:
        m = _mandate(conn, mid, co)
        if not m:
            return _err('Position not found', 404)
        if not _rights(conn, m)['set_caller']:
            return _err('Only the owner, a sourcer of this position or an admin can pick the caller.', 403)
        if caller not in _team(conn, co):
            return _err('Pick an active member of your company.')
        cm = conn.execute('SELECT caller_id FROM call_mandate WHERE mandate_id=?', (mid,)).fetchone()
        old = _int(cm['caller_id']) if cm else 0
        new_on_job = not _roles(conn, mid, caller)[2]
        _give_role(conn, co, mid, caller, 'is_caller', me)
        n = 0
        if old and old != caller:
            _pin_contacted(conn, co, mid, old)
            n = _hand_calls(conn, 'mandate_id=? AND caller_id=? AND candidate_id NOT IN (SELECT candidate_id FROM '
                                  'call_assign WHERE mandate_id=?)', [mid, old, mid], caller, get_cfg(conn, co))
        _set_default(conn, co, mid, caller, bool(d.get('include_existing')))
        if old != caller:
            _log_move(conn, co, mid, 0, old, caller, n)
        if new_on_job:
            _notify(conn, co, [caller], 'mandate_assigned', f"Caller: {m['role']}", [f"{m['role']} @ {m['client']}"], 0, mid, me)
        conn.commit()
        sync(conn, co)
        out = _team_view(conn, co, m)
    finally:
        conn.close()
    log_activity('call_desk.caller', f"{m['role']} @ {m['client']}: caller is {out['default_caller_name']}",
                 entity_type='mandate', entity_id=mid)
    return jsonify(dict(out, ok=True))


# ══════════════════════════════════════════════════════════════════════════
#  One candidate
# ══════════════════════════════════════════════════════════════════════════
def _task_out(t, names, now, cfg):
    late = t['status'] == 'open' and t['due_at'] <= _iso(_dt(now) - datetime.timedelta(minutes=cfg['grace_min']))
    return {'id': t['id'], 'kind': t['kind'], 'note': t['note'], 'due_at': t['due_at'], 'due': _nice(t['due_at']),
            'status': t['status'], 'late': late, 'caller_id': t['caller_id'], 'caller': names.get(_int(t['caller_id']), ''),
            'outcome': t['outcome'], 'outcome_label': OUTCOMES.get(t['outcome'], ('',))[0], 'outcome_note': t['outcome_note'],
            'done_at': t['done_at'], 'done': _nice(t['done_at']) if t['done_at'] else '', 'done_by': names.get(_int(t['done_by']), ''),
            'was_late': bool(t['was_late'])}


@bp.route('/candidates/<int:cid>/calls', methods=['GET'])
@login_required
def candidate_calls(cid):
    co = _co()
    conn = get_db()
    try:
        c = _candidate(conn, cid, co)
        if not c:
            return _err('Not found', 404)
        m = _mandate(conn, c['mandate_id'], co)
        if not m:
            return jsonify({'ok': True, 'position': None})
        now, cfg = ts(), get_cfg(conn, co)
        rows = conn.execute("SELECT * FROM call_tasks WHERE candidate_id=? AND mandate_id=? AND status!='cancelled' "
                            'ORDER BY id DESC LIMIT 30', (cid, m['id'])).fetchall()
        moves = conn.execute('SELECT * FROM call_moves WHERE mandate_id=? AND candidate_id IN (0,?) ORDER BY id DESC LIMIT 10',
                             (m['id'], cid)).fetchall()
        caller, src = caller_for(conn, co, cid, m['id']), sourcer_of(conn, cid)
        names = _names(conn, [caller, src, m['owner_uid']] + [r['caller_id'] for r in rows] + [r['done_by'] for r in rows]
                       + [x for v in moves for x in (v['from_user'], v['to_user'], v['moved_by'])])
        can, met = _rights(conn, m), contacted(conn, cid, m['id'])
        tasks = [_task_out(t, names, now, cfg) for t in rows]
        return jsonify({
            'ok': True, 'position': {'id': m['id'], 'role': m['role'], 'client': m['client']},
            'caller': {'id': caller, 'name': names.get(caller, '')}, 'sourcer': {'id': src, 'name': names.get(src, '')},
            'owner': {'id': m['owner_uid'], 'name': names.get(m['owner_uid'], '')}, 'contacted': met,
            'open': next((t for t in tasks if t['status'] == 'open'), None),
            'history': [t for t in tasks if t['status'] == 'done'],
            'moves': [{'from': names.get(v['from_user'], ''), 'to': names.get(v['to_user'], ''), 'by': names.get(v['moved_by'], ''),
                       'at': _nice(v['created_at'])} for v in moves],
            'team': list(_team(conn, co).values()),
            'can': {'set_caller': can['manage'] or (can['set_caller'] and not met),
                    'schedule': can['manage'] or can['sourcer'] or _uid() == caller,
                    'whatsapp': bool((can['manage'] or _uid() == caller) and conn.execute(
                        'SELECT 1 FROM wa_numbers WHERE company_id=? AND active=1 LIMIT 1', (co,)).fetchone())},
        })
    finally:
        conn.close()


@bp.route('/candidates/<int:cid>/caller', methods=['PUT'])
@login_required
def set_candidate_caller(cid):
    d, co, me = _body(), _co(), _uid()
    to = _int(d.get('caller_id'))
    conn = get_db()
    try:
        c = _candidate(conn, cid, co)
        m = _mandate(conn, c['mandate_id'], co) if c else None
        if not m:
            return _err('Not found', 404)
        can = _rights(conn, m)
        if not can['set_caller']:
            return _err('Only the owner, a sourcer of this position or an admin can pick the caller.', 403)
        if not can['manage'] and contacted(conn, cid, m['id']):
            return _err('This candidate has already been contacted. Ask the position owner to change the caller.', 403)
        if to not in _team(conn, co):
            return _err('Pick an active member of your company.')
        old = caller_for(conn, co, cid, m['id'])
        _give_role(conn, co, m['id'], to, 'is_caller', me)
        conn.execute('INSERT OR REPLACE INTO call_assign (candidate_id, mandate_id, company_id, caller_id, set_by, set_at) '
                     'VALUES (?,?,?,?,?,?)', (cid, m['id'], co, to, me, ts()))
        n = _hand_calls(conn, 'candidate_id=? AND mandate_id=?', [cid, m['id']], to, get_cfg(conn, co))
        if old != to:
            _log_move(conn, co, m['id'], cid, old, to, n)
            _notify(conn, co, [to], 'call_given', f"Candidate for you: {c['name']}", [f"{m['role']} @ {m['client']}"], cid, m['id'], me)
        # an old profile picked for this caller by hand gets its call now
        if c['stage'] in NEW_STAGES and not conn.execute('SELECT 1 FROM call_tasks WHERE candidate_id=? AND mandate_id=? LIMIT 1',
                                                         (cid, m['id'])).fetchone():
            cfg = get_cfg(conn, co)
            _new_task(conn, co, cid, m['id'], to, 'first', _iso(add_work_hours(_dt(ts()), cfg['sla_hours'], cfg)), by=me)
        conn.commit()
        name = _names(conn, [to]).get(to, '')
    finally:
        conn.close()
    log_activity('call_desk.caller', f"{c['name']}: caller is {name}", entity_type='candidate', entity_id=cid)
    return jsonify({'ok': True, 'caller': {'id': to, 'name': name}})


@bp.route('/candidates/<int:cid>/calls', methods=['POST'])
@login_required
def schedule_call(cid):
    """Fix (or move) the call time: {due_at, note}. A late call cannot be pushed
    ahead by its caller; it needs a result ("Call back later" asks for the new time)."""
    d, co, me = _body(), _co(), _uid()
    conn = get_db()
    try:
        c = _candidate(conn, cid, co)
        m = _mandate(conn, c['mandate_id'], co) if c else None
        if not m:
            return _err('Not found', 404)
        if (c['stage'] or '') in CLOSED_STAGES:
            return _err(f"This candidate is at “{c['stage']}”. Move the stage first.")
        can, now = _rights(conn, m), ts()
        caller = caller_for(conn, co, cid, m['id'])
        if not (can['manage'] or can['sourcer'] or me == caller):
            return _err('Only the caller, a sourcer, the owner or an admin can fix this call.', 403)
        if not caller:
            return _err('Pick a caller first.')
        try:
            due = _parse_due(d.get('due_at'), now)
        except ValueError as e:
            return _err(str(e))
        note = str(d.get('note') or '').strip()[:500]
        t = conn.execute("SELECT * FROM call_tasks WHERE candidate_id=? AND mandate_id=? AND status='open'",
                         (cid, m['id'])).fetchone()
        if t:
            if t['due_at'] <= now and not can['manage']:
                return _err('This call is already due. Fill in the result; choose “Call back later” to set a new time.', 409)
            conn.execute("UPDATE call_tasks SET due_at=?, kind='scheduled', note=CASE WHEN ?='' THEN note ELSE ? END, "
                         "warned_at='', late_at='', escalated_at='' WHERE id=? AND status='open'", (due, note, note, t['id']))
        else:
            _new_task(conn, co, cid, m['id'], caller, 'scheduled', due, note, me)
        if me != caller:
            _notify(conn, co, [caller], 'call_given', f"Call {c['name']} on {_nice(due)}", [note or f"{m['role']} @ {m['client']}"],
                    cid, m['id'], me)
        conn.commit()
    finally:
        conn.close()
    log_activity('call_desk.schedule', f"{c['name']}: call fixed for {_nice(due)}", entity_type='candidate', entity_id=cid)
    return jsonify({'ok': True, 'due_at': due, 'due': _nice(due)})


# ══════════════════════════════════════════════════════════════════════════
#  Lists
# ══════════════════════════════════════════════════════════════════════════
_LIST = ("SELECT t.*, c.name AS cname, c.phone, c.email, c.company AS ccompany, c.designation, c.experience, c.ctc_current, "
         "c.ctc_expected, c.notice_period, c.location AS cloc, c.stage, m.role AS mrole, m.client AS mclient, "
         "m.location AS mloc, COALESCE(m.assigned_user_id,0) AS owner_uid "
         "FROM call_tasks t JOIN candidates c ON c.id=t.candidate_id JOIN mandates m ON m.id=t.mandate_id "
         f"WHERE t.company_id=? AND t.status='open' AND {_ACTIVE_M} ")


def _list(conn, co, extra='', params=(), limit=500):
    now, cfg = ts(), get_cfg(conn, co)
    rows = conn.execute(_LIST + extra + ' ORDER BY t.due_at, t.id LIMIT ?', [co] + list(params) + [limit]).fetchall()
    cids = [r['candidate_id'] for r in rows]
    past, src = {}, {}
    for i in range(0, len(cids), 400):
        part = cids[i:i + 400]
        for h in conn.execute("SELECT candidate_id, mandate_id, outcome, outcome_note, done_at, done_by FROM call_tasks "
                              f"WHERE status='done' AND candidate_id IN ({_marks(part)}) ORDER BY id DESC", part):
            past.setdefault((h['candidate_id'], h['mandate_id']), []).append(h)
        try:
            for h in conn.execute('SELECT candidate_id, actor_id FROM stage_history WHERE id IN (SELECT MIN(id) FROM stage_history '
                                  f'WHERE candidate_id IN ({_marks(part)}) GROUP BY candidate_id)', part):
                src[h['candidate_id']] = _int(h['actor_id'])
        except Exception:
            pass
    names = _names(conn, [r['caller_id'] for r in rows] + [r['owner_uid'] for r in rows] + list(src.values())
                   + [h['done_by'] for v in past.values() for h in v[:3]])
    out = []
    for r in rows:
        hist = past.get((r['candidate_id'], r['mandate_id']), [])
        out.append(dict(_task_out(r, names, now, cfg), candidate={
            'id': r['candidate_id'], 'name': r['cname'], 'phone': r['phone'] or '', 'company': r['ccompany'] or '',
            'designation': r['designation'] or '', 'experience': r['experience'] or 0, 'ctc': r['ctc_current'] or 0,
            'expected': r['ctc_expected'] or 0, 'notice': r['notice_period'] or 0, 'location': r['cloc'] or '', 'stage': r['stage'] or ''},
            position={'id': r['mandate_id'], 'role': r['mrole'] or '', 'client': r['mclient'] or '', 'location': r['mloc'] or ''},
            owner=names.get(r['owner_uid'], ''), sourcer=names.get(src.get(r['candidate_id'], 0), ''), tries=len(hist),
            past=[{'label': OUTCOMES.get(h['outcome'], ('',))[0], 'note': h['outcome_note'], 'at': _nice(h['done_at']),
                   'by': names.get(_int(h['done_by']), '')} for h in hist[:3]]))
    return out


def _outcome_list():
    return [{'key': k, 'label': v[0], 'note_required': v[2], 'needs_time': v[3]} for k, v in OUTCOMES.items()]


@bp.route('/call-desk/mine', methods=['GET'])
@login_required
def my_calls():
    co, me = _co(), _uid()
    conn = get_db()
    try:
        sync(conn, co)
        # a removed caller keeps no window into the position
        calls = [t for t in _list(conn, co, 'AND t.caller_id=?', (me,)) if _usable(conn, co, t['position']['id'], me)]
        done = conn.execute("SELECT COUNT(*) n FROM call_tasks WHERE company_id=? AND done_by=? AND status='done' AND done_at>=?",
                            (co, me, ts()[:10])).fetchone()['n']
        lead = bool(is_company_admin()) or bool(conn.execute(
            f'SELECT 1 FROM mandates m WHERE m.owner_id=? AND m.assigned_user_id=? AND {_ACTIVE_M} LIMIT 1', (co, me)).fetchone())
        return jsonify({'ok': True, 'now': ts(), 'calls': calls, 'done_today': done, 'outcomes': _outcome_list(),
                        'can_lead': lead, 'is_admin': bool(is_company_admin())})
    finally:
        conn.close()


@bp.route('/call-desk/count', methods=['GET'])
@login_required
def my_count():
    """Small and cheap: for the pill in the app."""
    conn = get_db()
    try:
        now = ts()
        r = conn.execute("SELECT COUNT(*) n, COALESCE(SUM(t.due_at<=?),0) late FROM call_tasks t JOIN mandates m ON m.id=t.mandate_id "
                         f"WHERE t.company_id=? AND t.caller_id=? AND t.status='open' AND t.due_at<? AND {_ACTIVE_M}",
                         (now, _co(), _uid(), now[:10] + 'T23:59:59')).fetchone()
        return jsonify({'ok': True, 'today': r['n'], 'late': r['late']})
    finally:
        conn.close()


@bp.route('/call-desk/team', methods=['GET'])
@login_required
def team_calls():
    """Admins: every position. Owners: the positions they own."""
    co, me = _co(), _uid()
    adm = bool(is_company_admin())
    conn = get_db()
    try:
        sync(conn, co)
        extra, p = ('', []) if adm else ('AND m.assigned_user_id=? ', [me])
        calls = _list(conn, co, extra, p, 1000)
        day = ts()[:10]
        people = {}

        def row(uid):
            return people.setdefault(_int(uid), {'id': _int(uid), 'open': 0, 'late': 0, 'done': 0, 'done_late': 0, 'interested': 0})
        for t in calls:
            x = row(t['caller_id'])
            x['open'] += 1
            x['late'] += 1 if t['late'] else 0
        for r in conn.execute("SELECT t.done_by, COUNT(*) n, SUM(t.was_late) l, SUM(t.outcome='interested') i FROM call_tasks t "
                              "JOIN mandates m ON m.id=t.mandate_id WHERE t.company_id=? AND t.status='done' AND t.done_at>=? "
                              + extra + 'GROUP BY t.done_by', [co, day] + p):
            row(r['done_by']).update(done=r['n'], done_late=r['l'] or 0, interested=r['i'] or 0)
        names = _names(conn, people)
        for k, v in people.items():
            v['name'] = names.get(k, 'No caller')
        nocaller = [dict(r) for r in conn.execute(
            f"SELECT m.id, m.role, m.client FROM mandates m LEFT JOIN call_mandate cm ON cm.mandate_id=m.id WHERE m.owner_id=? "
            f"AND {_ACTIVE_M} AND COALESCE(cm.caller_id,0)=0 " + extra + 'ORDER BY m.id DESC LIMIT 200', [co] + p)]
        return jsonify({'ok': True, 'now': ts(), 'calls': calls, 'outcomes': _outcome_list(), 'no_caller': nocaller,
                        'people': sorted(people.values(), key=lambda v: (-v['late'], -v['open'], v['name'])),
                        'team': list(_team(conn, co).values()), 'is_admin': adm})
    finally:
        conn.close()


# ══════════════════════════════════════════════════════════════════════════
#  The result of a call
# ══════════════════════════════════════════════════════════════════════════
def _stage_known(conn, co, stage):
    """An agency with its own stage list: never move to a stage it does not have."""
    r = conn.execute("SELECT value FROM tenant_settings WHERE company_id=? AND key='pipeline_stages'", (co,)).fetchone()
    try:
        ids = [str((x.get('id') if isinstance(x, dict) else x) or '') for x in json.loads(r['value'])] if r and r['value'] else []
    except Exception:
        ids = []
    return not ids or stage in ids


@bp.route('/call-desk/tasks/<int:tid>/outcome', methods=['POST'])
@login_required
def save_outcome(tid):
    """{outcome, note, due_at}. This is the only way a call closes."""
    d, co, me = _body(), _co(), _uid()
    key = str(d.get('outcome') or '')
    note = str(d.get('note') or '').strip()[:1000]
    if key not in OUTCOMES:
        return _err('Choose what happened on the call.')
    label, to_stage, need_note, need_time = OUTCOMES[key]
    if need_note and len(note) < 3:
        return _err('Write the reason in a few words.')
    conn = get_db()
    try:
        t = conn.execute('SELECT * FROM call_tasks WHERE id=? AND company_id=?', (tid, co)).fetchone()
        c = _candidate(conn, t['candidate_id'], co) if t else None
        m = _mandate(conn, t['mandate_id'], co) if t else None
        if not (t and c and m):
            return _err('Call not found', 404)
        if me != _int(t['caller_id']) and not _rights(conn, m)['manage']:
            return _err('This call belongs to another caller.', 403)
        now, cfg = ts(), get_cfg(conn, co)
        due = ''
        if need_time or d.get('due_at'):
            if key not in ('call_back', 'no_answer'):
                return _err('Only “Call back later” and “No answer” take a new time.')
            try:
                due = _parse_due(d.get('due_at'), now)
            except ValueError as e:
                return _err(str(e))
        late = t['due_at'] <= _iso(_dt(now) - datetime.timedelta(minutes=cfg['grace_min']))
        if not conn.execute("UPDATE call_tasks SET status='done', outcome=?, outcome_note=?, done_by=?, done_at=?, was_late=? "
                            "WHERE id=? AND status='open'", (key, note, me, now, 1 if late else 0, tid)).rowcount:
            return _err('This call was already closed.', 409)

        cur, moved = c['stage'] or '', ''
        ok_move = to_stage and cur != to_stage and not _LATE_STAGE.search(cur) and _stage_known(conn, co, to_stage)
        if key == 'interested':
            ok_move = ok_move and cur in EARLY_STAGES
        if ok_move:
            moved = to_stage
            conn.execute('UPDATE candidates SET stage=?, updated_at=? WHERE id=?', (to_stage, now, c['id']))
        line = f"Call: {label}" + (f" — {note}" if note else '')
        conn.execute('INSERT INTO stage_history (candidate_id,from_stage,to_stage,note,created_at) VALUES (?,?,?,?,?)',
                     (c['id'], cur, moved or cur, line, now))

        caller = _int(t['caller_id']) or me
        nxt, owner = '', m['owner_uid']
        who = f"{c['name']} · {m['role']}"
        if key == 'call_back':
            nxt = due
        elif key == 'no_answer':
            tries = 0                                    # in a row, this one included
            for r in conn.execute("SELECT outcome FROM call_tasks WHERE candidate_id=? AND mandate_id=? AND status='done' "
                                  'ORDER BY id DESC', (c['id'], m['id'])):
                if r['outcome'] != 'no_answer':
                    break
                tries += 1
            if due or tries < cfg['max_tries']:
                nxt = due or _iso(add_work_hours(_dt(now), cfg['retry_hours'], cfg))
            else:
                _notify(conn, co, [owner], 'call_result', f"No answer after {tries} calls: {c['name']}", [who], c['id'], m['id'], me)
        elif key == 'wrong_number':
            _notify(conn, co, [sourcer_of(conn, c['id']), owner], 'call_result', f"Wrong number: {c['name']}",
                    [who, 'Correct the number on the profile, then fix a new call.'], c['id'], m['id'], me)
        elif key == 'interested':
            _notify(conn, co, [owner], 'call_result', f"Interested: {c['name']}", [who] + ([note] if note else []), c['id'], m['id'], me)
        if nxt:
            _new_task(conn, co, c['id'], m['id'], caller, 'scheduled', nxt, note, me)
        conn.commit()
    finally:
        conn.close()
    log_activity('call_desk.call', f"{c['name']}: {label}", entity_type='candidate', entity_id=c['id'],
                 meta={'outcome': key, 'late': bool(late), 'mandate_id': m['id']})
    return jsonify({'ok': True, 'stage': moved or cur, 'next_due_at': nxt, 'next_due': _nice(nxt) if nxt else '', 'was_late': bool(late)})


# ══════════════════════════════════════════════════════════════════════════
#  Handover: a caller leaves, or a position goes to someone else
# ══════════════════════════════════════════════════════════════════════════
def _carries(conn, co, uid):
    """Positions where this person calls, with what would move."""
    out = []
    for m in conn.execute(
            "SELECT m.id, m.role, m.client, COALESCE(m.assigned_user_id,0) AS owner_uid, COALESCE(cm.caller_id,0)=? AS is_default "
            "FROM mandates m LEFT JOIN call_mandate cm ON cm.mandate_id=m.id WHERE m.owner_id=? AND COALESCE(m.status,'')!='central' AND ("
            "COALESCE(cm.caller_id,0)=? OR EXISTS (SELECT 1 FROM call_tasks t WHERE t.mandate_id=m.id AND t.caller_id=? AND t.status='open') "
            "OR EXISTS (SELECT 1 FROM call_assign a WHERE a.mandate_id=m.id AND a.caller_id=?) OR EXISTS (SELECT 1 FROM mandate_assignees x "
            "WHERE x.mandate_id=m.id AND x.user_id=? AND x.is_active=1 AND x.is_caller=1)) ORDER BY m.id DESC",
            (uid, co, uid, uid, uid, uid)).fetchall():
        n = conn.execute("SELECT COUNT(*) n, COALESCE(SUM(due_at<=?),0) late FROM call_tasks WHERE mandate_id=? AND caller_id=? "
                         "AND status='open'", (ts(), m['id'], uid)).fetchone()
        out.append({'id': m['id'], 'role': m['role'], 'client': m['client'], 'owner_uid': m['owner_uid'],
                    'is_default': bool(m['is_default']), 'open': n['n'], 'late': n['late']})
    return out


@bp.route('/call-desk/handover', methods=['GET'])
@login_required
def handover_preview():
    co, me, frm = _co(), _uid(), _int(request.args.get('from_user'))
    conn = get_db()
    try:
        if not conn.execute('SELECT 1 FROM users WHERE id=? AND company_id=?', (frm, co)).fetchone():
            return _err('Pick a caller.', 404)
        rows = [r for r in _carries(conn, co, frm) if is_company_admin() or r['owner_uid'] == me]
        return jsonify({'ok': True, 'positions': rows})
    finally:
        conn.close()


@bp.route('/call-desk/handover', methods=['POST'])
@login_required
def handover():
    """{from_user, moves: [{mandate_id, to_user}]}. The old caller loses access to
    these positions unless they also own or source them."""
    d, co, me = _body(), _co(), _uid()
    frm = _int(d.get('from_user'))
    moves = {}
    for x in (d.get('moves') if isinstance(d.get('moves'), list) else [])[:500]:
        if isinstance(x, dict) and _int(x.get('mandate_id')) and _int(x.get('to_user')):
            moves[_int(x['mandate_id'])] = _int(x['to_user'])
    if not frm or not moves:
        return _err('Choose the positions and who takes them.')
    conn = get_db()
    try:
        team, cfg = _team(conn, co), get_cfg(conn, co)
        carried = {r['id']: r for r in _carries(conn, co, frm)}
        for mid, to in moves.items():
            m = carried.get(mid)
            if not m or not (is_company_admin() or m['owner_uid'] == me):
                return _err('You can only hand over positions you own.', 403)
            if to not in team or to == frm:
                return _err('Pick a different, active member of your company for each position.')
        total, per = 0, {}
        for mid, to in moves.items():
            _give_role(conn, co, mid, to, 'is_caller', me)
            conn.execute('UPDATE call_mandate SET caller_id=?, set_by=?, set_at=? WHERE mandate_id=? AND caller_id=?',
                         (to, me, ts(), mid, frm))
            conn.execute('UPDATE call_assign SET caller_id=?, set_by=?, set_at=? WHERE mandate_id=? AND caller_id=?',
                         (to, me, ts(), mid, frm))
            n = _hand_calls(conn, 'mandate_id=? AND caller_id=?', [mid, frm], to, cfg)
            _drop_role(conn, mid, frm, 'is_caller', force=True)
            _log_move(conn, co, mid, 0, frm, to, n)
            total += n
            per.setdefault(to, []).append(f"{carried[mid]['role']} @ {carried[mid]['client']}: {n} open call{'' if n == 1 else 's'}")
        old = _names(conn, [frm]).get(frm, 'another caller')
        for to, lines in per.items():
            _notify(conn, co, [to], 'call_given', f'Handed over from {old}', lines, 0, 0, me)
        conn.commit()
    finally:
        conn.close()
    log_activity('call_desk.handover', f'{old}: {len(moves)} position(s), {total} open call(s) handed over')
    return jsonify({'ok': True, 'positions': len(moves), 'calls': total})


# ══════════════════════════════════════════════════════════════════════════
#  Settings, page, script
# ══════════════════════════════════════════════════════════════════════════
@bp.route('/call-desk/settings', methods=['GET'])
@login_required
def read_settings():
    conn = get_db()
    try:
        return jsonify({'ok': True, 'settings': get_cfg(conn, _co()), 'limits': LIMITS})
    finally:
        conn.close()


@bp.route('/call-desk/settings', methods=['PUT'])
@login_required
def write_settings():
    if not is_company_admin():
        return _err('Only an admin can change these.', 403)
    d, co = _body(), _co()
    conn = get_db()
    try:
        cfg = get_cfg(conn, co)
        for k, (lo, hi) in LIMITS.items():
            if k in d:
                v = _int(d[k])
                if not lo <= v <= hi:
                    return _err(f"{k.replace('_', ' ').capitalize()} must be between {lo} and {hi}.")
                cfg[k] = v
        if 'sunday_off' in d:
            cfg['sunday_off'] = bool(d['sunday_off'])
        conn.execute("INSERT OR REPLACE INTO tenant_settings (company_id, key, value) VALUES (?, 'call_desk', ?)",
                     (co, json.dumps(cfg)))
        conn.commit()
        return jsonify({'ok': True, 'settings': cfg})
    finally:
        conn.close()


@pages.route('/call-desk')
def call_desk_page():
    if not _core().current_user():
        return redirect('/')
    with open(os.path.join(ROOT, 'call-desk.html'), encoding='utf-8') as f:
        return Response(f.read(), mimetype='text/html')


@pages.route('/call-desk.js')
def call_desk_js():
    with open(os.path.join(ROOT, 'call-desk.js'), encoding='utf-8') as f:
        return Response(f.read(), mimetype='application/javascript', headers={'Cache-Control': 'no-cache'})
