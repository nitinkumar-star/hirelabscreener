"""
Lessons (Screening Agent, Wave 3A). Company admins only.

A lesson says what the results of real people showed, and what to do next time.
  Suggested  written by SA, waits for the admin; nobody follows it
  Approved   in use
  Working    in use, and it helped
  Removed    not in use (also a suggestion the admin did not want); never deleted

A lesson is ABOUT one thing, and that decides who reads it:
  company, title, string  -> RA, in the Research Pack
  cards                   -> the screening, as a suggested rule of the existing rule book
  checks                  -> SA itself

Where it applies: one position, one client, or one family (proof from 2 clients).

The proof is stored as numbers of candidates and strings only. Names, stages and
reasons are read when they are shown, so a deleted person leaves nothing behind.

Approving changes nothing else. The admin then sees the prepared change (a draft
of the research note, a suggested screening rule or a line of the coverage
sheet) and puts it there with a second click. There is no second rule book.

Routes
  GET  /api/sa/lessons                  ?mandate_id= &status= &for= &brief=1 &offset=
  POST /api/sa/lessons                  suggest one (Claude or screen)
  POST /api/sa/lessons/<id>/<approve|reject|working|remove|keep>     ATS screen only; keep = SA's advice is not wanted
  GET  /api/sa/lessons/<id>/change      ?mandate_id=   the prepared change
  POST /api/sa/lessons/<id>/change      {"mandate_id"} or {"skip": true}        ATS screen only
  GET  /api/sa/desk                     what waits for the admin
  GET  /sa-lessons-ui.js                the screens
"""

import json
import os

from flask import Blueprint, Response, request

from modules import match_text as mt, register_migration
from modules.insight_capture import family_for, reason_label
from modules.ra_notes import _name, clean, company_key, job, save_version
from modules.ra_report import SHORTLISTED
from modules.ra_search import RUN, Bad, _admin, _body, _int, _lock, _via
from modules.sa_check import _line
from modules.shared import real_user_id, ts

bp = Blueprint('sa_lessons', __name__, url_prefix='/api/sa')
pages = Blueprint('sa_lessons_ui', __name__)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ABOUT = {'company': 'RA', 'title': 'RA', 'string': 'RA', 'cards': 'Screening', 'checks': 'SA'}       # about -> who reads it
LEVELS = ('position', 'client', 'family')
IN_USE = ('Approved', 'Working')
STATUSES = ('Suggested',) + IN_USE + ('Removed',)
MIN_PROOF, MAX_PROOF, MAX_WAITING, PAGE = 3, 30, 20, 20
PACK_CHARS = 1500
# a rejection for one of these says nothing about the company or the title
NOT_PROOF = {'ctc_gap', 'ctc_out_of_band', 'ctc_high', 'notice_period', 'notice_long', 'position_on_hold', 'location', 'counter_offer', 'personal'}


@register_migration
def migrate(conn):
    for sql in (
        '''CREATE TABLE IF NOT EXISTS sa_lessons (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, number INTEGER NOT NULL,
            status TEXT NOT NULL, about TEXT NOT NULL, verdict TEXT DEFAULT '', names TEXT DEFAULT '[]',
            seen TEXT NOT NULL, suggestion TEXT NOT NULL,
            level TEXT NOT NULL, mandate_id INTEGER DEFAULT 0, family_id INTEGER DEFAULT 0, client TEXT DEFAULT '', client_key TEXT DEFAULT '',
            created_by INTEGER DEFAULT 0, via TEXT DEFAULT '', created_at TEXT DEFAULT '',
            approved_by INTEGER DEFAULT 0, approved_at TEXT DEFAULT '', skipped_at TEXT DEFAULT '',
            UNIQUE (company_id, number)
        )''',
        'CREATE INDEX IF NOT EXISTS idx_sa_lessons ON sa_lessons(company_id, status, level)',
        '''CREATE TABLE IF NOT EXISTS sa_lesson_proof (
            lesson_id INTEGER NOT NULL, company_id INTEGER NOT NULL, kind TEXT NOT NULL, ref_id INTEGER NOT NULL,   -- kind: candidate | string
            PRIMARY KEY (lesson_id, kind, ref_id)
        )''',
        '''CREATE TABLE IF NOT EXISTS sa_lesson_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, lesson_id INTEGER NOT NULL,
            event TEXT NOT NULL, note TEXT DEFAULT '', user_id INTEGER DEFAULT 0, via TEXT DEFAULT '', created_at TEXT DEFAULT ''
        )''',
        'CREATE INDEX IF NOT EXISTS idx_sa_lesson_log ON sa_lesson_log(lesson_id)',
        '''CREATE TABLE IF NOT EXISTS sa_lesson_places (
            lesson_id INTEGER NOT NULL, company_id INTEGER NOT NULL, mandate_id INTEGER NOT NULL DEFAULT 0,
            place TEXT NOT NULL, ref_id INTEGER DEFAULT 0, user_id INTEGER DEFAULT 0, created_at TEXT DEFAULT '',
            PRIMARY KEY (lesson_id, mandate_id)
        )''',
    ):
        conn.execute(sql)
    conn.commit()


def label(n):
    return 'L-%03d' % n


def _me():
    return int(real_user_id() or 0)


def _log(conn, co, lid, event, note='', via='screen'):
    conn.execute('INSERT INTO sa_lesson_log (company_id, lesson_id, event, note, user_id, via, created_at) VALUES (?,?,?,?,?,?,?)', (co, lid, event, note, _me(), via, ts()))


def _family_of(conn, co, mid):
    return conn.execute('SELECT f.id, f.name FROM ra_job_family j JOIN ra_families f ON f.id=j.family_id AND f.company_id=j.company_id '
                        'WHERE j.mandate_id=? AND j.company_id=?', (mid, co)).fetchone()


# ══════════════════════════════════════════════════════════════════════════
#  The proof
# ══════════════════════════════════════════════════════════════════════════
def reason_for(conn, co, cid, stage):
    """The latest reason written for this person in this stage, or None."""
    return conn.execute('SELECT reason_code, detail, client_feedback, created_at FROM candidate_reasons WHERE owner_id=? AND candidate_id=? AND LOWER(TRIM(stage))=? '
                        'ORDER BY id DESC LIMIT 1', (co, cid, ' '.join(str(stage or '').lower().split()))).fetchone()


def _person(conn, co, cid):
    """What became of one candidate: side 'good', 'bad' or '' (no result yet), and what is wrong with it as proof."""
    c = conn.execute('SELECT c.id, c.name, c.company, c.designation, c.stage, c.mandate_id, c.phone, c.email, c.copied_from, m.role, m.client '
                     'FROM candidates c LEFT JOIN mandates m ON m.id=c.mandate_id AND m.owner_id=c.owner_id WHERE c.id=? AND c.owner_id=?', (cid, co)).fetchone()
    if not c:
        return None
    link = conn.execute("SELECT l.person_id, l.cv_result, l.cv_reason, p.company, p.title FROM sa_links l LEFT JOIN ra_people p ON p.id=l.person_id AND p.company_id=l.company_id "
                        "WHERE l.company_id=? AND l.candidate_id=? AND l.status='linked' ORDER BY l.id DESC LIMIT 1", (co, cid)).fetchone()
    from modules.naukri_screen import redact
    stage, fam = ' '.join(str(c['stage'] or '').lower().split()), family_for(c['stage'])
    p = {'c': c, 'person_id': link['person_id'] if link else 0, 'side': '', 'code': '', 'reason': '', 'no_reason': False,
         'companies': [x for x in (c['company'], link['company'] if link else '') if x], 'titles': [x for x in (c['designation'], link['title'] if link else '') if x]}
    if fam:
        r = reason_for(conn, co, cid, stage)
        p['side'] = 'bad'
        if not r or (r['reason_code'] == 'other' and not (r['detail'] or r['client_feedback'])):
            p['no_reason'] = True
        else:
            p['code'], p['reason'] = r['reason_code'], ': '.join(x for x in (reason_label(r['reason_code'], fam), redact(r['detail'] or '')[:160]) if x)
    elif stage in SHORTLISTED:
        p['side'], p['reason'] = 'good', c['stage']
    elif link and link['cv_result'] in ('good', 'wrong'):
        p['side'], p['reason'] = ('good' if link['cv_result'] == 'good' else 'bad'), 'Card versus CV: ' + (link['cv_reason'] or link['cv_result'])
    return p


def _different(people):
    """How many different human beings: the same person can be in the ATS more than once."""
    from modules.matching import _digits
    from modules.naukri_screen import norm_name
    groups = []
    for p in people:
        c = p['c']
        k = {('id', c['copied_from'] or c['id']), ('id', c['id']), ('n', norm_name(c['name']), company_key(c['company'] or ''))}
        k |= {x for x in (('p', p['person_id']), ('ph', _digits(c['phone'])), ('e', (c['email'] or '').strip().lower())) if x[1]}
        same = [g for g in groups if g & k]
        groups = [g for g in groups if not g & k] + [k.union(*same)]
    return len(groups)


def _strings_of(conn, co, pid):
    return {r[0] for r in conn.execute('SELECT DISTINCT string_id FROM ra_sightings WHERE company_id=? AND person_id=? AND string_id>0', (co, pid))} if pid else set()


def _has(text, phrase_words):
    w = mt.company_words(text)
    n = len(phrase_words)
    return bool(n) and any(w[i:i + n] == phrase_words for i in range(len(w) - n + 1))


def check(conn, co, x, cids, sids):
    """Refuse a lesson whose proof does not carry it. x: about, verdict, names, seen, suggestion, level, mandate_id, family_id, client_key."""
    people, bad = [], {}

    def no(why, cid):
        bad.setdefault(why, []).append(str(cid))
    for cid in cids:
        p = _person(conn, co, cid)
        if not p:
            no('not found in the ATS', cid)
        elif p['no_reason']:
            no('rejected, but no reason is written (fill it in Missing reasons)', cid)
        elif not p['side']:
            no('no result yet: not rejected, not shortlisted, CV not compared', cid)
        else:
            people.append(p)
            c, text = p['c'], ' '.join([x['seen'], x['suggestion']] + x['names'])
            who = mt.words(c['name'])
            w = mt.words(text)
            if len(who) > 1 and any(w[i:i + len(who)] == who for i in range(len(w))):
                raise Bad('Leave names of people out of the lesson. The candidate numbers are the proof.')
            if x['level'] == 'position' and c['mandate_id'] != x['mandate_id']:
                no('not on this position', cid)
            elif x['level'] == 'client' and company_key(c['client'] or '') != x['client_key']:
                no('not on a job of this client: a lesson from one client stays with that client', cid)
            elif x['level'] == 'family' and (_family_of(conn, co, c['mandate_id']) or {'id': 0})['id'] != x['family_id']:
                no('not on a job of this family', cid)
            if x['verdict'] and p['side'] != x['verdict']:
                no('the result of this person says the opposite', cid)
            # also when the lesson is said to be about something else but speaks about this person's company
            names_it = x['about'] in ('company', 'title') or (x['verdict'] != 'good' and any(_has(text, mt.company_words(n)) for n in p['companies']))
            if p['code'] in NOT_PROOF and names_it:
                no('rejected for pay, notice period, location, a counter offer, personal reasons or a position on hold: that says nothing about the company or title', cid)
            if x['about'] == 'company' and not any(mt.same_company(a, n) or mt.same_company(n, a) for a in p['companies'] for n in x['names']):
                no('does not work at a company named in the lesson', cid)
            if x['about'] == 'title' and not any(set(mt.words(n)) <= set(mt.words(t)) for t in p['titles'] for n in x['names']):
                no('does not have a title named in the lesson', cid)
            if x['about'] == 'string' and not _strings_of(conn, co, p['person_id']) & set(sids):
                no('not linked to a string named in the lesson', cid)
    if bad:
        raise Bad('Not saved. These candidates cannot be used as proof. ' + ' '.join('%s: %s.' % (', '.join(sorted(set(v), key=int)), k) for k, v in bad.items()), 409)
    n = _different(people)
    if n < MIN_PROOF:
        raise Bad('Not saved: a lesson needs at least %d different people as proof, this one has %d.' % (MIN_PROOF, n), 409)
    if x['about'] == 'company':
        alone = [a for a in x['names'] if not any(mt.same_company(b, a) or mt.same_company(a, b) for p in people for b in p['companies'])]
        if alone:
            raise Bad('Not saved: no person in the proof works at ' + ', '.join(alone) + '.', 409)
    if x['level'] == 'family' and len({company_key(p['c']['client'] or '') for p in people} - {''}) < 2:
        raise Bad('Not saved: a lesson for a whole family needs people of at least 2 clients. Save it for this client instead.', 409)
    return people


# ══════════════════════════════════════════════════════════════════════════
#  Reading
# ══════════════════════════════════════════════════════════════════════════
def _fits(conn, co, mid):
    """(SQL, values): the lessons that apply to one job."""
    m, f = job(conn, co, mid), _family_of(conn, co, mid)
    return "((l.level='position' AND l.mandate_id=?) OR (l.level='client' AND l.client_key<>'' AND l.client_key=?) OR (l.level='family' AND l.family_id=?))", \
        [mid, company_key(m['client'] or ''), f['id'] if f else -1]


def _where_text(l):
    return 'Family: ' + (l['family'] or '') if l['level'] == 'family' else 'Client: ' + l['client'] if l['level'] == 'client' else 'Position: %s, %s' % (l['role'] or '', l['client'])


def _out(conn, co, l, brief):
    refs = conn.execute('SELECT kind, ref_id FROM sa_lesson_proof WHERE lesson_id=? ORDER BY ref_id', (l['id'],)).fetchall()
    proof = []
    for r in refs:
        p = _person(conn, co, r['ref_id']) if r['kind'] == 'candidate' else None
        if p:
            c = p['c']
            x = {'candidate_id': c['id'], 'company': c['company'] or '', 'title': c['designation'] or '', 'stage': c['stage'] or '', 'reason': p['reason']}
            proof.append(x if brief else dict(x, name=c['name'], job=', '.join(y for y in (c['role'], c['client']) if y)))
        elif r['kind'] == 'candidate':
            proof.append({'candidate_id': r['ref_id'], 'gone': True})
    out = {'id': l['id'], 'lesson': label(l['number']), 'status': l['status'], 'for': ABOUT[l['about']], 'about': l['about'], 'verdict': l['verdict'], 'names': json.loads(l['names'] or '[]'),
           'seen': l['seen'], 'suggestion': l['suggestion'], 'applies_to': _where_text(l), 'level': l['level'], 'proof': proof,
           'strings': [s[0] for s in conn.execute("SELECT s.number FROM sa_lesson_proof p JOIN ra_strings s ON s.id=p.ref_id AND s.company_id=p.company_id WHERE p.lesson_id=? AND p.kind='string' ORDER BY s.id", (l['id'],))],
           'at': l['created_at'], 'approved_at': l['approved_at'], 'suggested_status': l['advice'], 'suggested_why': l['advice_why'] if l['advice'] else ''}
    if not brief:
        done = conn.execute('SELECT p.place, p.ref_id, p.created_at, m.role, m.client FROM sa_lesson_places p LEFT JOIN mandates m ON m.id=p.mandate_id AND m.owner_id=p.company_id '
                            'WHERE p.lesson_id=? ORDER BY p.created_at', (l['id'],)).fetchall()
        out.update(by=_name(conn, l['created_by']), via=l['via'], done=[{'place': d['place'], 'job': ', '.join(y for y in (d['role'], d['client']) if y), 'at': d['created_at']} for d in done],
                   change_waits=l['status'] in IN_USE and l['about'] != 'checks' and not done and not l['skipped_at'],
                   log=[{'event': g['event'], 'note': g['note'], 'by': _name(conn, g['user_id']), 'via': g['via'], 'at': g['created_at']}
                        for g in conn.execute('SELECT * FROM sa_lesson_log WHERE lesson_id=? ORDER BY id', (l['id'],)).fetchall()])
    return out


SELECT = ('SELECT l.*, m.role, f.name AS family FROM sa_lessons l LEFT JOIN mandates m ON m.id=l.mandate_id AND m.owner_id=l.company_id '
          'LEFT JOIN ra_families f ON f.id=l.family_id AND f.company_id=l.company_id WHERE l.company_id=?')


def _get(conn, co, lid):
    l = conn.execute(SELECT + ' AND l.id=?', (co, lid)).fetchone()
    if not l:
        raise Bad('Lesson not found.', 404)
    return l


@bp.route('/lessons', methods=['GET'])
@_admin
def lessons(conn, co):
    """Lessons of the Screening Agent: those that apply to a mandate, or all. Without status: the ones in use."""
    a = request.args
    where, v = '', []
    if a.get('mandate_id'):
        s, w = _fits(conn, co, _int(a['mandate_id']))
        where, v = ' AND ' + s, w
    st = [x for x in (a.get('status') or ','.join(IN_USE)).split(',') if x in STATUSES] if a.get('status') != 'all' else list(STATUSES)
    where += ' AND l.status IN (%s)' % ','.join('?' * len(st))
    v += st
    if a.get('for'):
        ab = [k for k, who in ABOUT.items() if who.lower() == a['for'].lower()]
        where += ' AND l.about IN (%s)' % ','.join('?' * len(ab))
        v += ab
    offset = max(0, _int(a.get('offset')))
    total = conn.execute('SELECT COUNT(*) FROM sa_lessons l WHERE l.company_id=?' + where, [co] + v).fetchone()[0]
    rows = conn.execute(SELECT + where + " ORDER BY l.status='Suggested' DESC, l.id DESC LIMIT ? OFFSET ?", [co] + v + [PAGE, offset]).fetchall()
    return {'lessons': [_out(conn, co, l, a.get('brief') == '1') for l in rows], 'total': total, 'next_offset': offset + PAGE if offset + PAGE < total else None,
            'note': 'Follow only lessons with status Approved or Working. A Suggested lesson is not approved and must not be followed.'}


def for_pack(conn, co, mid):
    """The lessons RA follows on this job, as short lines for the Research Pack. Never a Suggested one."""
    s, v = _fits(conn, co, mid)
    out, used, rows = [], 0, conn.execute(SELECT + ' AND ' + s + " AND l.status IN ('Approved','Working') AND l.about IN ('company','title','string') "
                                          "ORDER BY l.status='Working' DESC, l.approved_at DESC, l.id DESC LIMIT 60", [co] + v).fetchall()
    for l in rows:
        t = '%s (%s, %s): %s Seen: %s' % (label(l['number']), l['status'], _where_text(l), l['suggestion'], l['seen'])
        if used + len(t) > PACK_CHARS and out:
            out.append('%d more: read them with sa_read_lessons.' % (len(rows) - len(out)))
            break
        out.append(t)
        used += len(t)
    return out


# ══════════════════════════════════════════════════════════════════════════
#  Suggesting
# ══════════════════════════════════════════════════════════════════════════
def _ids(v, what, limit):
    if not isinstance(v, list) or len(v) > limit or any(isinstance(x, bool) or not isinstance(x, (int, str)) for x in v):
        raise Bad('%s must be a list of at most %d.' % (what, limit))
    return v


@bp.route('/lessons', methods=['POST'])
@_admin
def suggest(conn, co):
    d = _body()
    about, level, verdict = (str(d.get(k) or '').strip().lower() for k in ('about', 'level', 'verdict'))
    if about not in ABOUT:
        raise Bad('about must be one of: ' + ', '.join(ABOUT) + '.')
    if level not in LEVELS:
        raise Bad('level must be one of: ' + ', '.join(LEVELS) + '.')
    if ABOUT[about] == 'RA' and verdict not in ('good', 'bad'):
        raise Bad("verdict must be 'good' or 'bad' for a lesson about a company, title or string.")
    if verdict not in ('', 'good', 'bad'):
        raise Bad("verdict must be 'good', 'bad' or left out.")
    seen, text = _line(d.get('seen'), limit=300), _line(d.get('suggestion'), limit=240)
    names = []
    for n in _ids(d.get('names') or [], 'names', 10):
        n = _line(n, need=False, limit=80)
        if n and n.lower() not in [y.lower() for y in names]:
            names.append(n)
    if ABOUT[about] == 'RA' and not names:
        raise Bad('names is required: the companies, titles or string numbers this lesson is about.')
    m = job(conn, co, _int(d.get('mandate_id')))
    f = _family_of(conn, co, m['id'])
    if level == 'family' and not f:
        raise Bad('This job has no family yet. The admin chooses it in the RA tab, Screening rules.', 409)
    if level == 'client' and not company_key(m['client'] or ''):
        raise Bad('This job has no client name.', 409)
    cids = sorted({_int(i) for i in _ids(d.get('candidate_ids') or [], 'candidate_ids', MAX_PROOF)} - {0})
    wanted = [str(s).strip().upper() for s in _ids(d.get('strings') or [], 'strings', 20)] + ([n.upper() for n in names] if about == 'string' else [])
    sids = set()
    for s in wanted:
        r = conn.execute('SELECT id, status FROM ra_strings WHERE company_id=? AND number=?', (co, s)).fetchone()
        if not r or r['status'] not in RUN:
            raise Bad('Search string %s was not found, or was not run yet.' % s, 404)
        sids.add(r['id'])
    x = {'about': about, 'verdict': verdict, 'names': names, 'seen': seen, 'suggestion': text, 'level': level, 'mandate_id': m['id'],
         'family_id': f['id'] if f and level == 'family' else 0, 'client_key': company_key(m['client'] or '') if level != 'family' else ''}
    from modules import sa_links
    sa_links.work(conn, co)
    _lock(conn)
    check(conn, co, x, cids, sids)
    live = conn.execute("SELECT * FROM sa_lessons WHERE company_id=? AND status<>'Removed' AND about=? AND level=?", (co, about, level)).fetchall()
    key = lambda l: {' '.join(mt.words(n)) for n in l}
    for l in live:
        here = l['mandate_id'] == m['id'] if level == 'position' else l['client_key'] == x['client_key'] if level == 'client' else l['family_id'] == x['family_id']
        if here and l['verdict'] == verdict and (key(json.loads(l['names'])) >= key(names) if names else mt.words(l['suggestion']) == mt.words(text)):
            raise Bad('This is already lesson %s (%s).' % (label(l['number']), l['status']), 409)
    if conn.execute("SELECT COUNT(*) FROM sa_lessons WHERE company_id=? AND status='Suggested'", (co,)).fetchone()[0] >= MAX_WAITING:
        raise Bad('%d lessons already wait for the admin. They should be answered first.' % MAX_WAITING, 409)
    n = (conn.execute('SELECT MAX(number) FROM sa_lessons WHERE company_id=?', (co,)).fetchone()[0] or 0) + 1
    lid = conn.execute("INSERT INTO sa_lessons (company_id, number, status, about, verdict, names, seen, suggestion, level, mandate_id, family_id, client, client_key, created_by, via, created_at) "
                       "VALUES (?,?,'Suggested',?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (co, n, about, verdict, json.dumps(names, ensure_ascii=False), seen, text, level, m['id'], x['family_id'],
                        (m['client'] or '') if level != 'family' else '', x['client_key'], _me(), _via(d), ts())).lastrowid
    conn.executemany('INSERT INTO sa_lesson_proof (lesson_id, company_id, kind, ref_id) VALUES (?,?,?,?)', [(lid, co, 'candidate', i) for i in cids] + [(lid, co, 'string', i) for i in sorted(sids)])
    _log(conn, co, lid, 'suggested', via=_via(d))
    conn.commit()
    return {'lesson': _out(conn, co, _get(conn, co, lid), True), 'note': 'Suggested only. Nobody follows it until a company admin approves it on the ATS screen: RA Desk, or the RA tab of the job.'}


# ══════════════════════════════════════════════════════════════════════════
#  The admin's answer
# ══════════════════════════════════════════════════════════════════════════
def _screen_only(d):
    if _via(d) == 'claude':
        raise Bad('Only the admin can decide this, on the ATS screen.', 403)


@bp.route('/lessons/<int:lid>/<any(approve,reject,working,remove,keep):what>', methods=['POST'])
@_admin
def decide(conn, co, lid, what):
    d = _body()
    _screen_only(d)
    _get(conn, co, lid)
    why = _line(d.get('reason'), need=what == 'remove')
    _lock(conn)
    l = _get(conn, co, lid)
    allowed = {'approve': ('Suggested',), 'reject': ('Suggested',), 'working': ('Approved',), 'remove': IN_USE, 'keep': IN_USE}[what]
    if l['status'] not in allowed:
        raise Bad('This lesson is %s now. Open the page again.' % l['status'], 409)
    if what == 'approve':
        refs = conn.execute('SELECT kind, ref_id FROM sa_lesson_proof WHERE lesson_id=?', (lid,)).fetchall()
        try:                                                     # a stage or a reason may have changed since it was suggested
            check(conn, co, dict(dict(l), names=json.loads(l['names'])), [r['ref_id'] for r in refs if r['kind'] == 'candidate'], [r['ref_id'] for r in refs if r['kind'] == 'string'])
        except Bad as e:
            raise Bad(str(e).replace('Not saved', 'Not approved, because the proof has changed', 1), e.code)
        conn.execute("UPDATE sa_lessons SET status='Approved', approved_by=?, approved_at=? WHERE id=?", (_me(), ts(), lid))
    elif what != 'keep':
        conn.execute('UPDATE sa_lessons SET status=? WHERE id=?', ('Working' if what == 'working' else 'Removed', lid))
    conn.execute("UPDATE sa_lessons SET advice='' WHERE id=?", (lid,))
    _log(conn, co, lid, {'approve': 'approved', 'reject': 'not approved', 'working': 'working', 'remove': 'removed', 'keep': 'stays as it is'}[what], why)
    conn.commit()
    return {'lesson': _out(conn, co, _get(conn, co, lid), False)}


# ══════════════════════════════════════════════════════════════════════════
#  The prepared change
# ══════════════════════════════════════════════════════════════════════════
IN_NOTE = {'target': 'Target', 'ok': 'Acceptable', 'avoid': 'Avoid', 'doubtful': 'Doubtful'}


def _jobs(conn, co, l):
    """Jobs where this lesson can be put. A family lesson about companies, titles or cards goes to the family itself."""
    if l['level'] == 'position':
        rows = conn.execute('SELECT id, role, client FROM mandates WHERE id=? AND owner_id=?', (l['mandate_id'], co)).fetchall()
    elif l['level'] == 'family':
        if l['about'] != 'string':
            return None
        rows = conn.execute("SELECT m.id, m.role, m.client FROM ra_job_family j JOIN mandates m ON m.id=j.mandate_id AND m.owner_id=j.company_id WHERE j.company_id=? AND j.family_id=? "
                            "AND LOWER(COALESCE(NULLIF(m.status,''),'active'))='active' ORDER BY m.id DESC LIMIT 100", (co, l['family_id'])).fetchall()
    else:
        rows = [r for r in conn.execute("SELECT id, role, client FROM mandates WHERE owner_id=? AND LOWER(COALESCE(NULLIF(status,''),'active'))='active' ORDER BY id DESC", (co,)).fetchall()
                if company_key(r['client'] or '') == l['client_key']][:100]
    done = {r[0] for r in conn.execute('SELECT mandate_id FROM sa_lesson_places WHERE lesson_id=?', (l['id'],))}
    return [{'id': r['id'], 'job': ', '.join(x for x in (r['role'], r['client']) if x)} for r in rows if r['id'] not in done]


def _note_change(conn, co, l, mid):
    """(new body, lines that say what changes) of the job's research note."""
    last = conn.execute("SELECT body FROM ra_notes WHERE company_id=? AND mandate_id=? AND status IN ('draft','approved') ORDER BY version DESC LIMIT 1", (co, mid)).fetchone()
    old = json.loads(last['body']) if last else clean({})
    names, good, tag, lines = json.loads(l['names']), l['verdict'] == 'good', label(l['number']), []
    new = json.loads(json.dumps(old))
    if l['about'] == 'company':
        groups = new['companies']
        for n in names:
            k, to = company_key(n), 'target' if good else 'doubtful'
            at = next((g for g in IN_NOTE for c in groups.get(g) or [] if company_key(c['name']) == k), '')
            if at == 'avoid' or at == to or (good and at == 'ok'):
                lines.append('%s: stays in %s' % (n, IN_NOTE[at]))
                continue
            if at:
                groups[at] = [c for c in groups[at] if company_key(c['name']) != k]
            groups[to].append({'name': n[:60], 'proof': '%s: %s' % (tag, l['seen'])})
            lines.append('%s: %s %s' % (n, 'from %s to' % IN_NOTE[at] if at else 'add to', IN_NOTE[to]))
    else:
        if l['about'] == 'title':
            have = {x.lower() for x in new['titles']}
            for n in names:
                if good and n.lower() not in have:
                    new['titles'].append(n)
                    lines.append('Add the title: ' + n)
                elif not good and n.lower() in have:
                    new['titles'] = [x for x in new['titles'] if x.lower() != n.lower()]
                    lines.append('Take out the title: ' + n)
        field = 'worked' if good else 'not_worked'
        text = '%s, %s: %s %s' % (tag, ', '.join(names), l['seen'], l['suggestion'])
        if tag + ',' not in new[field]:
            new[field] = (new[field] + '\n' + text).strip()
            lines.append('%s: %s' % ('What worked' if good else 'What did not work', text))
    return clean(new, old), old, lines


def _plan(conn, co, l, mid):
    """What will be written, and where. mid: the chosen job (0 for a family's own rule or sheet)."""
    if l['about'] == 'cards':
        return 'rule', ['New suggested screening rule for %s: %s' % ('the family' if l['level'] == 'family' else 'this job', l['suggestion'])], None
    if l['level'] == 'family' and l['about'] != 'string':
        from modules import ra_coverage as cov
        lines = []
        for n in json.loads(l['names']):
            r = conn.execute('SELECT hidden FROM ra_coverage WHERE company_id=? AND family_id=? AND kind=? AND name_key=?', (co, l['family_id'], l['about'], cov._key(l['about'], n) or n.lower())).fetchone()
            lines.append('%s: %s, with the note "%s"' % (n, ('is on the coverage sheet and stays' if r and not r['hidden'] else 'add to the coverage sheet') if l['verdict'] == 'good'
                                                         else 'take off the coverage sheet' if r and not r['hidden'] else 'keep off the coverage sheet', label(l['number'])))
        return 'coverage', lines, None
    body, old, lines = _note_change(conn, co, l, mid)
    return 'note', lines, body if body != old else None


NEXT = {'note': 'Saved as a draft of the research note. It counts after you approve the draft.', 'rule': 'Saved as a suggested screening rule. It counts after you approve the rule.',
        'coverage': 'The coverage sheet is changed.'}


@bp.route('/lessons/<int:lid>/change', methods=['GET'])
@_admin
def change(conn, co, lid):
    """The change that an approved lesson prepares: where it goes and what will be written. Nothing is saved."""
    l = _get(conn, co, lid)
    if l['status'] not in IN_USE or l['about'] == 'checks':
        raise Bad('This lesson has no change to put anywhere.', 409)
    jobs = _jobs(conn, co, l)
    if jobs is None:
        if conn.execute('SELECT 1 FROM sa_lesson_places WHERE lesson_id=?', (lid,)).fetchone():
            raise Bad('This change is already done.', 409)
        place, lines, _b = _plan(conn, co, l, 0)
        return {'place': place, 'lines': lines, 'jobs': [], 'mandate_id': 0, 'can_save': True}
    if not jobs:
        raise Bad('There is no active job left where this can be put.', 409)
    ids = [j['id'] for j in jobs]
    mid = _int(request.args.get('mandate_id')) or (l['mandate_id'] if l['mandate_id'] in ids else ids[0])
    if mid not in ids:
        raise Bad('This lesson does not belong to that job, or is already there.', 409)
    place, lines, body = _plan(conn, co, l, mid)
    return {'place': place, 'lines': lines, 'jobs': jobs, 'mandate_id': mid, 'can_save': place != 'note' or body is not None,
            'draft_waits': place == 'note' and bool(conn.execute("SELECT 1 FROM ra_notes WHERE company_id=? AND mandate_id=? AND status='draft'", (co, mid)).fetchone())}


@bp.route('/lessons/<int:lid>/change', methods=['POST'])
@_admin
def put_change(conn, co, lid):
    d = _body()
    _screen_only(d)
    l = _get(conn, co, lid)
    if l['status'] not in IN_USE or l['about'] == 'checks':
        raise Bad('Approve the lesson first.', 409)
    if d.get('skip') is True:
        _lock(conn)
        conn.execute('UPDATE sa_lessons SET skipped_at=? WHERE id=?', (ts(), lid))
        _log(conn, co, lid, 'prepared change not wanted')
        conn.commit()
        return {'message': 'Nothing was changed. The lesson itself stays in use.'}
    jobs, mid, ref = _jobs(conn, co, l), _int(d.get('mandate_id')), 0
    if jobs is None:
        mid = 0
    elif mid not in [j['id'] for j in jobs]:
        raise Bad('Choose a job this lesson belongs to. It may already be there.', 409)
    from modules import ra_coverage as cov, ra_rules as rules
    if l['about'] == 'cards':
        rules._catch_up(conn, co, mid)
    _lock(conn)
    if _get(conn, co, lid)['status'] not in IN_USE or conn.execute('SELECT 1 FROM sa_lesson_places WHERE lesson_id=? AND mandate_id=?', (lid, mid)).fetchone():
        raise Bad('This change is already done, or the lesson was removed. Open the page again.', 409)
    place, lines, body = _plan(conn, co, l, mid)
    if place == 'rule':
        where = {'level': 'position', 'family_id': 0, 'mandate_id': mid} if mid else {'level': 'family', 'family_id': l['family_id'], 'mandate_id': 0}
        ref = rules.add_suggestion(conn, co, where, l['suggestion'], '%s: %s' % (label(l['number']), l['seen']), 'screen')
    elif place == 'note':
        if body is None:
            raise Bad('The research note already says this.', 409)
        ref = save_version(conn, co, mid, body, 'screen')
    else:
        for n in json.loads(l['names']):
            iid, _new = cov._add(conn, co, l['family_id'], l['about'], n, via='screen')
            note = conn.execute('SELECT note FROM ra_coverage WHERE id=?', (iid,)).fetchone()['note'] or ''
            conn.execute('UPDATE ra_coverage SET note=?, hidden=? WHERE id=?', (('%s\n%s: %s' % (note, label(l['number']), l['seen'])).strip()[:500], 0 if l['verdict'] == 'good' else 1, iid))
    conn.execute('INSERT INTO sa_lesson_places (lesson_id, company_id, mandate_id, place, ref_id, user_id, created_at) VALUES (?,?,?,?,?,?,?)', (lid, co, mid, place, ref, _me(), ts()))
    _log(conn, co, lid, 'put into the ' + {'rule': 'rule book', 'note': 'research note', 'coverage': 'coverage sheet'}[place])
    conn.commit()
    return {'place': place, 'message': NEXT[place]}


# ══════════════════════════════════════════════════════════════════════════
#  RA Desk
# ══════════════════════════════════════════════════════════════════════════
@bp.route('/desk', methods=['GET'])
@_admin
def desk(conn, co):
    """Screening Agent on the RA Desk: lessons, prepared changes, wrong Skips, tags and missing reasons that wait for the admin."""
    from modules.sa_reasons import missing
    rows = conn.execute(SELECT + " AND l.status<>'Removed' ORDER BY l.id DESC", (co,)).fetchall()
    out = [_out(conn, co, l, False) for l in rows if l['status'] == 'Suggested']
    done = {r[0] for r in conn.execute('SELECT lesson_id FROM sa_lesson_places WHERE company_id=?', (co,))}
    change_ = [_out(conn, co, l, False) for l in rows if l['status'] in IN_USE and l['about'] != 'checks' and l['id'] not in done and not l['skipped_at']][:30]
    advice = [_out(conn, co, l, False) for l in rows if l['status'] in IN_USE and l['advice']][:30]
    change_ = [x for x in change_ if not x['suggested_status']]                  # shown once: with the question first
    skips = conn.execute("SELECT r.mandate_id, m.role, m.client, COUNT(*) AS n FROM sa_checks k JOIN (SELECT group_id, MIN(mandate_id) AS mandate_id FROM ext_screen_runs WHERE company_id=? GROUP BY group_id) r "
                         "ON r.group_id=k.group_id JOIN mandates m ON m.id=r.mandate_id AND m.owner_id=k.company_id WHERE k.company_id=? AND k.opinion='wrong_skip' AND k.decision='' "
                         'GROUP BY r.mandate_id ORDER BY n DESC LIMIT 30', (co, co)).fetchall()
    return {'lessons': out, 'advice': advice, 'changes': change_, 'in_use': sum(1 for l in rows if l['status'] in IN_USE),
            'wrong_skips': [{'mandate_id': r['mandate_id'], 'job': ', '.join(x for x in (r['role'], r['client']) if x), 'count': r['n']} for r in skips],
            'tags': conn.execute("SELECT COUNT(DISTINCT person_id) FROM sa_tag_log WHERE company_id=? AND status='suggested'", (co,)).fetchone()[0],
            'missing_reasons': len(missing(conn, co))}


@pages.route('/sa-lessons-ui.js')
def sa_lessons_ui_js():
    with open(os.path.join(ROOT, 'sa-lessons-ui.js'), encoding='utf-8') as fh:
        return Response(fh.read(), mimetype='application/javascript', headers={'Cache-Control': 'no-cache'})
