"""
Interview Coordination — modules/interview_coord.py (candidate profile tab + Team Chat card)

Run:   pytest test_interview_coord.py -q
"""
import io
import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

CO, OTHER = 9910, 9911
ADMIN, RIYA, AMIT, OADMIN = 99101, 99102, 99103, 99104
M_R, M_O = 99201, 99202
C_R, C_O, C_OFF = 99301, 99302, 99303


@pytest.fixture(scope='module')
def srv():
    os.environ.setdefault('DATA_DIR', tempfile.mkdtemp(prefix='ivc_'))
    import contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        import server
    server.app.config['TESTING'] = True
    conn = server.get_db(); c = conn.cursor(); now = server.ts()

    def ins(t, **kw):
        c.execute(f"INSERT OR REPLACE INTO {t} ({','.join(kw)}) VALUES ({','.join('?' * len(kw))})", list(kw.values()))

    ins('companies', id=CO, name='Coord Co', status='active', created_at=now)
    ins('companies', id=OTHER, name='Coord Other', status='active', created_at=now)
    for uid, un, dn, co, adm in ((ADMIN, 'ivc_admin', 'Nitin Admin', CO, 1), (RIYA, 'ivc_riya', 'Riya Sharma', CO, 0),
                                 (AMIT, 'ivc_amit', 'Amit Coord', CO, 0), (OADMIN, 'ivc_other', 'Other Boss', OTHER, 1)):
        ins('users', id=uid, username=un, password_hash='x', display_name=dn, role='user', status='approved',
            company_id=co, is_company_admin=adm, created_at=now)
    ins('mandates', id=M_R, role='Riya Job', client='Client', status='active', owner_id=CO, assigned_user_id=RIYA, created_at=now)
    ins('mandates', id=M_O, role='Other Job', client='Client', status='active', owner_id=OTHER, assigned_user_id=OADMIN, created_at=now)
    for uid in (RIYA, AMIT):
        c.execute("INSERT OR IGNORE INTO mandate_assignees (company_id, mandate_id, user_id, is_primary, added_by, added_at, is_active) "
                  "VALUES (?,?,?,?,?,?,1)", (CO, M_R, uid, 1 if uid == RIYA else 0, RIYA, now))
    for cid, mid, name, co, st in ((C_R, M_R, 'Asha Verma', CO, 'Shared with Client'), (C_O, M_O, 'Other Person', OTHER, 'Screening'),
                                   (C_OFF, M_R, 'Offer Person', CO, 'Offered')):
        ins('candidates', id=cid, mandate_id=mid, name=name, company='ABB', designation='Sales Engineer', stage=st,
            owner_id=co, created_at=now)
    conn.commit(); conn.close()
    yield server


def cl(server, uid):
    c = server.app.test_client()
    with c.session_transaction() as s:
        s['user_id'] = uid
    return c


def test_add_slots_moves_stage_and_messages_concerned_recruiter(srv):
    amit = cl(srv, AMIT)
    r = amit.get('/api/candidates/%d/interview-coord' % C_R).get_json()
    assert r['ok'] and [u['id'] for u in r['concerned']] == [RIYA]       # job's primary recruiter, never the poster
    assert r['can_cancel'] is False                                         # Amit is not the main recruiter

    r = amit.post('/api/candidates/%d/interview-coord' % C_R, json={
        'slots': ['2026-12-03T15:00', '2026-12-02T11:00', '2026-12-02T11:00'], 'round_name': 'Round 1', 'mode': 'video'}).get_json()
    assert r['ok'] and r['stage_moved'] and r['stage'] == 'Interview Inprocess'
    assert [s['slot_at'] for s in r['request']['slots']] == ['2026-12-02T11:00', '2026-12-03T15:00']   # de-duplicated, sorted
    assert [u['id'] for u in r['sent_to']] == [RIYA]

    conn = srv.get_db()
    assert conn.execute('SELECT stage FROM candidates WHERE id=?', (C_R,)).fetchone()['stage'] == 'Interview Inprocess'
    m = conn.execute('SELECT m.* FROM interview_avail_msgs x JOIN chat_messages m ON m.id=x.message_id WHERE x.avail_id=?',
                     (r['id'],)).fetchone()
    assert m and ('<s:%d>' % r['id']) in m['body'] and ('<@%d>' % RIYA) in m['body'] and m['user_id'] == AMIT
    ch = conn.execute('SELECT * FROM chat_channels WHERE id=?', (m['channel_id'],)).fetchone()
    assert ch['kind'] == 'dm' and ch['dm_key'] == '%d:%d' % (min(AMIT, RIYA), max(AMIT, RIYA))
    conn.close()

    # Riya sees the message with a live slot card she can act on
    riya = cl(srv, RIYA)
    msgs = riya.get('/api/chat/channels/%d/messages' % m['channel_id']).get_json()
    card = msgs['refs']['s:%d' % r['id']]
    assert card['cand_name'] == 'Asha Verma' and card['can_lock'] and card['can_cancel'] and len(card['slots']) == 2


def test_lock_books_interview_and_releases_others_then_main_recruiter_cancels(srv):
    amit, riya = cl(srv, AMIT), cl(srv, RIYA)
    r = amit.post('/api/candidates/%d/interview-coord' % C_R, json={'slots': ['2026-12-10T10:00', '2026-12-11T10:00']}).get_json()
    s1, s2 = [s['id'] for s in r['request']['slots']]

    j = riya.post('/api/interview-coord/slots/%d/lock' % s1).get_json()
    assert j['ok'] and j['interview_id']
    st = {s['id']: s['status'] for s in j['request']['slots']}
    assert st == {s1: 'locked', s2: 'released'} and j['request']['status'] == 'locked'
    assert j['card']['status'] == 'locked'
    assert riya.post('/api/interview-coord/slots/%d/lock' % s2).status_code == 400   # no second lock

    conn = srv.get_db()
    iv = conn.execute('SELECT * FROM interviews WHERE id=?', (j['interview_id'],)).fetchone()
    assert iv['scheduled_at'] == '2026-12-10T10:00' and iv['status'] == 'scheduled' and iv['owner_id'] == CO
    replies = conn.execute('SELECT body FROM chat_messages WHERE parent_id IN '
                           '(SELECT message_id FROM interview_avail_msgs WHERE avail_id=?)', (r['id'],)).fetchall()
    assert any('Locked' in x['body'] for x in replies)
    conn.close()

    # Only the main recruiter (job's primary) or an admin may cancel
    assert amit.post('/api/interview-coord/slots/%d/cancel' % s1, json={}).status_code == 403
    j = riya.post('/api/interview-coord/slots/%d/cancel' % s1, json={'reason': 'Client panel unavailable'}).get_json()
    assert j['ok'] and j['request']['status'] == 'cancelled'
    conn = srv.get_db()
    assert conn.execute('SELECT status FROM interviews WHERE id=?', (iv['id'],)).fetchone()['status'] == 'cancelled'
    conn.close()

    # ... and add fresh slots afterwards
    j = riya.post('/api/candidates/%d/interview-coord' % C_R, json={'slots': ['2026-12-15T12:00']}).get_json()
    assert j['ok'] and j['request']['status'] == 'open'
    assert cl(srv, ADMIN).post('/api/interview-coord/slots/%d/cancel' % j['request']['slots'][0]['id']).get_json()['ok']


def test_validation_and_offered_stage_not_pulled_back(srv):
    amit = cl(srv, AMIT)
    assert amit.post('/api/candidates/%d/interview-coord' % C_R, json={'slots': []}).status_code == 400
    assert amit.post('/api/candidates/%d/interview-coord' % C_R, json={'slots': ['tomorrow']}).status_code == 400
    r = amit.post('/api/candidates/%d/interview-coord' % C_OFF, json={'slots': ['2026-12-20T10:00']}).get_json()
    assert r['ok'] and not r['stage_moved']
    # nobody ticked -> saved without a chat message
    r = amit.post('/api/candidates/%d/interview-coord' % C_R, json={'slots': ['2026-12-21T10:00'], 'notify': [0]}).get_json()
    assert r['ok'] and r['sent_to'] == []


def test_other_agency_cannot_touch(srv):
    other = cl(srv, OADMIN)
    assert other.get('/api/candidates/%d/interview-coord' % C_R).status_code == 404
    assert other.post('/api/candidates/%d/interview-coord' % C_R, json={'slots': ['2026-12-03T15:00']}).status_code == 404
    conn = srv.get_db()
    sid = conn.execute('SELECT id FROM interview_avail_slots WHERE company_id=? ORDER BY id LIMIT 1', (CO,)).fetchone()['id']
    conn.close()
    assert other.post('/api/interview-coord/slots/%d/lock' % sid).status_code in (403, 404)
    assert other.post('/api/interview-coord/slots/%d/cancel' % sid, json={}).status_code in (403, 404)
