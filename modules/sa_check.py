"""
Screening check (Screening Agent, Wave 1)

The screening AI marks every Naukri card. The Screening Agent (SA, in Claude)
rechecks only the doubtful ones. Code picks them, without an AI call:
  1 no verdict                                    5 high Maybe
  2 works at an avoid company or the client,      6 Skip that nearly became Maybe
    but is not Skip                               7 a few other Skips, the same ones each time
  3 Skip, but works at a target company now
  4 Open
Every card outside these groups is counted, never hidden. Two cards of one
person count once, with the latest card.

The current employer is read again from the card with today's code and company
lists, so mistakes of old screenings show up. The AI's verdict and score are
never changed: SA's opinion and the admin's decision are kept beside them.

A wrong Skip becomes Open only after the admin's yes. That yes is also saved as
the admin's own decision in screen_feedback, where the screening AI learns from
it. SA's opinion alone never is.

Routes (company admins only)
  GET  /api/sa/screening/<analysis>/list     check list (?offset=)
  POST /api/sa/screening/<analysis>/checks   {"items": [{"n", "opinion", "reason"}]}
  POST /api/sa/screening/<analysis>/decide   {"items": [{"n", "name"}], "answer": "yes"|"no"|"undo", "confirmed", "user_words"}
  POST /api/sa/screening/<analysis>/cvs      {"items": [{"n", "reason"}]}   CVs to open, best first
  POST /api/sa/screening/<analysis>/opened   {"n", "opened": true}
  GET  /api/sa/mandate/<id>                  the screen (?analysis_id=)
  GET  /api/sa/mandate/<id>/cvs              CVs that were added, card next to CV (?string_id= &analysis_id= &offset=)
  POST /api/sa/cvs/<link>/result             {"result": "good"|"wrong"|"unsure", "reason"}
  GET  /api/sa/score-effect                  what the score would do if an earlier job never counted as the current one
  GET  /sa-ui.js                             the screen
"""

import hashlib
import json
import os
import re

from flask import Blueprint, Response, request

from modules import card_facts as cf
from modules import match_text as mt
from modules import ra_people, register_migration, sa_links
from modules.ra_notes import job
from modules.ra_pack import REJECTED, SELECTED
from modules.ra_report import SHORTLISTED, SUBMITTED, reached
from modules.ra_search import Bad, _admin, _body, _int, _lock, _via
from modules.shared import real_user_id, ts

bp = Blueprint('sa_check', __name__, url_prefix='/api/sa')
pages = Blueprint('sa_check_ui', __name__)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

HIGH_MAYBE = cf.OPEN_AT - 8                    # 60 while Open starts at 68
NEAR_MAYBE = cf.MAYBE_AT - 7                   # 38 while Maybe starts at 45
RANDOM_SKIPS = 8
PAGE_CARDS, PAGE_CHARS, CARD_TEXT = 45, 36000, 520     # the whole answer stays under 40,000 characters
MAX_CVS = 30
WHY = {'no_verdict': 'no verdict', 'avoid': 'works at an avoid company or the client, but is not Skip',
       'target': 'Skip, but works at a target company now', 'open': 'Open', 'high_maybe': 'high Maybe',
       'near_maybe': 'Skip, but nearly Maybe', 'random': 'random Skip'}
ORDER = list(WHY)
OPINIONS = ('agree', 'wrong_skip', 'wrong_open', 'unsure')
_NOT_JOB = re.compile(r'\b(fe)?males?\b|\bwom[ae]n\b|\b(gender|religion|caste|muslim|hindu|christian|sikh|lady|ladies|pregnan\w*|married|unmarried)\b', re.I)
_CARD_NOISE = re.compile(r'^(ai_text|trending|actively applying|view phone number|call candidate|verified.*|\d+ similar profiles|comment|save|\||more|cv|\d{1,4}|'
                         r'modified .*|(currently )?active.*|candidate (default )?profile)$', re.I)


@register_migration
def migrate(conn):
    for sql in (
        '''CREATE TABLE IF NOT EXISTS sa_checks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, group_id INTEGER NOT NULL, mandate_id INTEGER NOT NULL,
            person_id INTEGER NOT NULL, run_id INTEGER NOT NULL, card_no INTEGER NOT NULL, ai_verdict TEXT DEFAULT '', ai_score REAL,
            opinion TEXT NOT NULL, reason TEXT DEFAULT '', created_by INTEGER DEFAULT 0, via TEXT DEFAULT '', created_at TEXT DEFAULT '',
            decision TEXT DEFAULT '', decided_by INTEGER DEFAULT 0, decided_via TEXT DEFAULT '', decided_words TEXT DEFAULT '', decided_at TEXT DEFAULT '',
            feedback_before TEXT DEFAULT '',
            UNIQUE (company_id, group_id, person_id)
        )''',
        '''CREATE TABLE IF NOT EXISTS sa_cv_list (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, group_id INTEGER NOT NULL, mandate_id INTEGER NOT NULL,
            list_no INTEGER NOT NULL, position INTEGER NOT NULL, person_id INTEGER NOT NULL, reason TEXT DEFAULT '',
            created_by INTEGER DEFAULT 0, via TEXT DEFAULT '', created_at TEXT DEFAULT '',
            opened_by INTEGER DEFAULT 0, opened_at TEXT DEFAULT '',
            UNIQUE (company_id, group_id, list_no, person_id)
        )''',
        # cards on each pasted page (Screen Naukri Page only: the extension does not send the whole page)
        '''CREATE TABLE IF NOT EXISTS sa_pages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, group_id INTEGER NOT NULL,
            expected INTEGER, found INTEGER DEFAULT 0, saved INTEGER DEFAULT 0, created_at TEXT DEFAULT ''
        )''',
        'CREATE INDEX IF NOT EXISTS idx_sa_pages ON sa_pages(company_id, group_id)',
    ):
        conn.execute(sql)
    conn.commit()


def note_page(conn, mid, run_ids, expected, found, saved):
    """Called by the Screen Naukri Page after a page was screened."""
    r = conn.execute('SELECT company_id, group_id FROM ext_screen_runs WHERE id=? AND mandate_id=?', (run_ids[-1] if run_ids else 0, mid)).fetchone()
    if r:
        conn.execute('INSERT INTO sa_pages (company_id, group_id, expected, found, saved, created_at) VALUES (?,?,?,?,?,?)',
                     (r['company_id'], r['group_id'], expected, found, saved, ts()))
        conn.commit()


# ══════════════════════════════════════════════════════════════════════════
#  Reading a screening
# ══════════════════════════════════════════════════════════════════════════
def _companies(conn, co, m):
    r = conn.execute('SELECT profile FROM mandate_job_profile WHERE company_id=? AND mandate_id=?', (co, m['id'])).fetchone()
    try:
        c = json.loads(r['profile'] or '{}').get('companies') if r else {}
    except ValueError:
        c = {}
    return mt.resolve_companies(c, m['client'] or '')


def _short(text):
    out = ' / '.join(l for l in (' '.join(x.split()).strip(' |,') for x in str(text or '').split('\n')) if l and not _CARD_NOISE.match(l))
    return out[:CARD_TEXT] + ('...' if len(out) > CARD_TEXT else '')


class Screening:
    """One analysis: every person once, with the latest card. The long card texts are read when needed."""

    def __init__(self, conn, co, gid):
        from modules.naukri_screen import redact
        self.conn, self.co, self.gid = conn, co, gid
        head = conn.execute('SELECT mandate_id FROM ext_screen_runs WHERE company_id=? AND group_id=? ORDER BY id LIMIT 1', (co, gid)).fetchone()
        if not head:
            raise Bad('Screening not found.', 404)
        self.m = job(conn, co, head['mandate_id'])
        for (rid,) in conn.execute('SELECT r.id FROM ext_screen_runs r WHERE r.company_id=? AND r.group_id=? AND NOT EXISTS (SELECT 1 FROM ra_runs_done d WHERE d.run_id=r.id)', (co, gid)).fetchall():
            ra_people.save_people(conn, rid)
        who = {(s['run_id'], s['card_no']): s['person_id'] for s in conn.execute('SELECT run_id, card_no, person_id FROM ra_sightings WHERE company_id=? AND group_id=?', (co, gid))}
        lists, people, n = _companies(conn, co, self.m), {}, 0
        self.first_run = 0
        for r in conn.execute('SELECT id, cards FROM ext_screen_runs WHERE company_id=? AND group_id=? ORDER BY id', (co, gid)):
            self.first_run = self.first_run or r['id']
            for i, c in enumerate(json.loads(r['cards'] or '[]')):
                n += 1
                text = c.get('card') or ''
                cur = cf.current_line(text) and not cf.previous_only(text)
                v = c.get('verdict') if c.get('verdict') in ('open', 'maybe', 'skip') else 'unknown'
                pid = who.get((r['id'], i)) or -n                      # -n: this card could not be saved as a person
                people[pid] = {'pid': pid, 'n': n, 'run': r['id'], 'no': i, 'name': redact(' '.join(str(c.get('name') or '').split()))[:80], 'verdict': v, 'score': c.get('score'),
                               'reason': c.get('reason') or '', 'dupe': c.get('dupe') or '', 'class': cf.company_class(text, lists)[0] if cur else ''}
        self.cards, self.people = n, people
        self.by_n = {p['n']: p for p in people.values()}
        self.checks = {r['person_id']: r for r in conn.execute('SELECT * FROM sa_checks WHERE company_id=? AND group_id=?', (co, gid))}

    def pick(self):
        """[(person, [reasons])], in the order to check them."""
        def why(p):
            v, s, out = p['verdict'], p['score'] or 0, []
            if v == 'unknown':
                out.append('no_verdict')
            if v != 'skip' and p['class'] == 'avoid':
                out.append('avoid')
            if v == 'skip' and p['class'] == 'target':
                out.append('target')
            if v == 'open':
                out.append('open')
            if v == 'maybe' and s >= HIGH_MAYBE:
                out.append('high_maybe')
            if v == 'skip' and NEAR_MAYBE <= s < cf.MAYBE_AT:
                out.append('near_maybe')
            return out
        got = [(p, why(p)) for p in self.people.values()]
        rest = [p for p, w in got if not w and p['verdict'] == 'skip']
        rest.sort(key=lambda p: hashlib.sha1(('%s:%s' % (self.gid, p['pid'])).encode()).hexdigest())   # mixed, but the same each time
        got = [x for x in got if x[1]] + [(p, ['random']) for p in rest[:RANDOM_SKIPS]]
        return sorted(got, key=lambda x: (ORDER.index(x[1][0]), -(x[0]['score'] or 0), x[0]['n']))

    def card(self, p):
        r = self.conn.execute('SELECT cards FROM ext_screen_runs WHERE id=?', (p['run'],)).fetchone()
        return json.loads(r['cards'] or '[]')[p['no']]

    def find(self, item):
        """The person of {"n": card number}."""
        p = self.by_n.get(_int(item.get('n')) if isinstance(item, dict) else 0)
        if not p:
            raise Bad('Card number %s is not in this screening, or it is an older card of a person who is there twice. Read the check list again.'
                      % (item.get('n') if isinstance(item, dict) else item))
        if p['pid'] < 0:
            raise Bad('Card %d is still being saved. Try again in a few minutes.' % p['n'], 409)
        return p

    def counts(self, picked):
        by = lambda ps: {v: sum(1 for p in ps if p['verdict'] == v) for v in ('open', 'maybe', 'skip', 'unknown')}
        ids = {p['pid'] for p, _w in picked}
        groups = {}
        for _p, w in picked:
            groups[w[0]] = groups.get(w[0], 0) + 1
        return dict(by(self.people.values()), cards=self.cards, people=len(self.people), same_person_again=self.cards - len(self.people),
                    to_check=len(picked), checked=len(self.checks), to_check_by_reason={WHY[k]: groups[k] for k in ORDER if k in groups},
                    not_in_the_list=by([p for p in self.people.values() if p['pid'] not in ids]))

    def warning(self):
        """Were cards of the pasted pages lost?"""
        rows = self.conn.execute('SELECT expected, found, saved FROM sa_pages WHERE company_id=? AND group_id=?', (self.co, self.gid)).fetchall()
        if not rows:
            return '', 'It is not known how many cards were pasted: the extension and older screenings do not record it. Compare with the number on Naukri.'
        lost = sum(max(0, (r['expected'] or 0) - r['found']) for r in rows)
        unsaved = sum(max(0, r['found'] - r['saved']) for r in rows)
        out = []
        if lost:
            out.append('About %d cards of the pasted pages could not be read. Paste those pages again.' % lost)
        if unsaved:
            out.append('%d cards were screened but could not be saved.' % unsaved)
        return ' '.join(out), ''


def _in_ats(conn, co, mid, cards):
    """{n: {'job', 'client', 'stage', 'this_job', 'candidate_id', 'sure'}} for cards {n, name, card} of people who are in the ATS now."""
    from modules.naukri_screen import match_level, norm_name
    rows, index = {}, {}
    for r in conn.execute("SELECT c.id, c.name, c.company, c.stage, c.mandate_id, m.role, m.client, m.status FROM candidates c JOIN mandates m ON m.id=c.mandate_id "
                          'WHERE c.owner_id=?', (co,)):
        rows[r['id']] = r
        for w in set(norm_name(r['name']).split()):
            index.setdefault(w, set()).add(r['id'])
    out = {}
    for c in cards:
        hits = []
        for i in set().union(*(index.get(w, ()) for w in set(norm_name(c['name']).split()))):
            r = rows[i]
            lvl = match_level({'name': c['name'], 'text': c['card']}, {'name': r['name'], 'company': r['company']})
            here = r['mandate_id'] == mid
            if lvl == 'strong' or (lvl == 'name' and here):        # the same name on another job is only noise
                hits.append((lvl != 'strong', not here, -i, r))
        if hits:
            no, away, _i, r = min(hits, key=lambda h: h[:3])
            pool = r['status'] == 'central'
            out[c['n']] = {'candidate_id': r['id'], 'job': 'Central Database' if pool else r['role'] or '', 'client': '' if pool else r['client'] or '',
                           'stage': r['stage'] or '', 'this_job': not away, 'sure': not no}
    return out


def _facts(sc, p, card):
    """What the card shows, short."""
    who = ra_people.person_of(card)
    f = card.get('facts') or {}
    old = who['no_current_job']
    return {'n': p['n'], 'name': p['name'], 'title': '' if old else who['title'], 'company': '' if old else who['company'],
            'no_current_job': ('Last job: ' + ' at '.join(x for x in (who['title'], who['company']) if x)) if old else '', 'previous_company': who['previous_company'],
            'experience': who['experience'], 'ctc': f.get('ctc') if f.get('ctc') is not None else cf.parse_ctc(card.get('card')), 'city': who['location'],
            'verdict': p['verdict'], 'score': p['score'], 'ai_reason': re.sub(r'^⚠ Already in HireLab.*?\. (?=\S)', '', p['reason'])[:200]}


def _check_out(c):
    return {'opinion': c['opinion'], 'reason': c['reason'], 'admin_said': c['decision']} if c else None


def _size(x):
    t = json.dumps(x, ensure_ascii=False, indent=2)            # as the connector sends it, one level deeper
    return len(t) + 4 * (t.count('\n') + 1) + 2


# ══════════════════════════════════════════════════════════════════════════
#  Check list
# ══════════════════════════════════════════════════════════════════════════
@bp.route('/screening/<int:gid>/list', methods=['GET'])
@_admin
def check_list(conn, co, gid):
    """Doubtful cards of one Naukri screening for the Screening Agent: picked by code, short, page by page (?offset=)."""
    sc = Screening(conn, co, gid)
    picked, offset = sc.pick(), max(0, _int(request.args.get('offset')))
    warn, unknown = sc.warning()
    out = {'analysis_id': gid, 'mandate_id': sc.m['id'], 'job': sc.m['role'] or '', 'client': sc.m['client'] or '',
           'limits': {'open_from': cf.OPEN_AT, 'maybe_from': cf.MAYBE_AT}, 'counts': sc.counts(picked), 'missing_cards': warn or unknown, 'offset': offset}
    page = [(p, w, sc.card(p)) for p, w in picked[offset:offset + PAGE_CARDS]]
    ats = _in_ats(conn, co, sc.m['id'], [{'n': p['n'], 'name': p['name'], 'card': c.get('card') or ''} for p, _w, c in page])
    seen = {r['id']: r['first_seen'] for r in conn.execute('SELECT id, first_seen FROM ra_people WHERE company_id=? AND first_run<? AND id IN (%s)' % ','.join('?' * len(page)),
                                                          [co, sc.first_run] + [p['pid'] for p, _w, _c in page])}
    rows, size = [], _size(out)
    for p, w, c in page:
        x = dict(_facts(sc, p, c), why=[WHY[k] for k in w], in_ats=ats.get(p['n']), seen_before=(seen.get(p['pid']) or '')[:10],
                 card=_short(c.get('card')), check=_check_out(sc.checks.get(p['pid'])))
        size += _size(x)
        if rows and size > PAGE_CHARS:
            break
        rows.append(x)
    end = offset + len(rows)
    return dict(out, cards=rows, left=max(0, len(picked) - end), next_offset=end if rows and end < len(picked) else None)


# ══════════════════════════════════════════════════════════════════════════
#  SA's checks and the admin's decision
# ══════════════════════════════════════════════════════════════════════════
def _line(v, need=True, limit=240):
    from modules.naukri_screen import redact
    v = ' '.join(str(v or '').split())
    if need and len(v) < 5:
        raise Bad('Write one short reason.')
    if len(v) > limit:
        raise Bad('The reason has %d characters, the limit is %d.' % (len(v), limit))
    if redact(v) != v:
        raise Bad('Leave phone numbers and e-mail addresses out of the reason.')
    if _NOT_JOB.search(v):
        raise Bad('The reason must be about the job only: no gender, religion, caste or family status.')
    return v


def _items(d, limit):
    items = d.get('items')
    if not isinstance(items, list) or not items:
        raise Bad('items is empty.')
    if len(items) > limit:
        raise Bad('Send at most %d at a time.' % limit)
    return items


@bp.route('/screening/<int:gid>/checks', methods=['POST'])
@_admin
def save_checks(conn, co, gid):
    d = _body()
    sc, todo = Screening(conn, co, gid), {}
    for it in _items(d, 60):
        p, op = sc.find(it), str(it.get('opinion') or '')
        if op not in OPINIONS:
            raise Bad('Card %d: opinion must be one of %s.' % (p['n'], ', '.join(OPINIONS)))
        if (op == 'wrong_skip' and p['verdict'] not in ('skip', 'unknown')) or (op == 'wrong_open' and p['verdict'] not in ('open', 'maybe')) \
                or (op == 'agree' and p['verdict'] == 'unknown'):
            raise Bad('Card %d is %s, so "%s" does not fit.' % (p['n'], p['verdict'], op))
        was = sc.checks.get(p['pid'])
        if was and was['decision'] and op != was['opinion']:
            raise Bad('Card %d: the admin already decided about it.' % p['n'], 409)
        todo[p['pid']] = (p, op, _line(it.get('reason')))
    _lock(conn)
    for p, op, why in todo.values():
        conn.execute('INSERT INTO sa_checks (company_id, group_id, mandate_id, person_id, run_id, card_no, ai_verdict, ai_score, opinion, reason, created_by, via, created_at) '
                     'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(company_id, group_id, person_id) DO UPDATE SET run_id=excluded.run_id, card_no=excluded.card_no, '
                     'ai_verdict=excluded.ai_verdict, ai_score=excluded.ai_score, opinion=excluded.opinion, reason=excluded.reason, created_by=excluded.created_by, '
                     "via=excluded.via, created_at=excluded.created_at WHERE decision=''",
                     (co, gid, sc.m['id'], p['pid'], p['run'], p['no'], p['verdict'], p['score'], op, why, int(real_user_id() or 0), _via(d), ts()))
    conn.commit()
    return {'saved': len(todo), 'waiting_for_the_admin': _waiting(conn, co, gid), 'note': 'The verdict and score of the screening AI did not change.'}


def _waiting(conn, co, gid):
    return conn.execute("SELECT COUNT(*) FROM sa_checks WHERE company_id=? AND group_id=? AND opinion='wrong_skip' AND decision=''", (co, gid)).fetchone()[0]


def _teach(conn, co, sc, p, why):
    """The admin's yes, as their own decision for the screening AI. Returns what stood there before."""
    from modules.screen_feedback import MAX_TEXT, card_hash
    from modules.naukri_screen import redact
    c = sc.card(p)
    name, text = redact(c.get('name') or '')[:80], redact(c.get('card') or '')[:MAX_TEXT]
    key = (co, sc.m['id'], card_hash(name, text))
    was = conn.execute('SELECT my_verdict, reason FROM screen_feedback WHERE company_id=? AND mandate_id=? AND card_hash=?', key).fetchone()
    conn.execute("INSERT INTO screen_feedback (company_id, mandate_id, card_hash, user_id, card_key, name, card_text, ai_verdict, ai_score, ai_reason, my_verdict, reason, created_at, updated_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?,?,'open',?,?,?) ON CONFLICT(company_id, mandate_id, card_hash) DO UPDATE SET my_verdict='open', reason=excluded.reason, "
                 'user_id=excluded.user_id, updated_at=excluded.updated_at',
                 key + (int(real_user_id() or 0), str(c.get('key') or '')[:80], name, text, p['verdict'], p['score'], p['reason'][:240], why, ts(), ts()))
    return json.dumps({'hash': key[2], 'my_verdict': was['my_verdict'] if was else '', 'reason': was['reason'] if was else ''})


@bp.route('/screening/<int:gid>/decide', methods=['POST'])
@_admin
def decide(conn, co, gid):
    d = _body()
    answer, words, claude = d.get('answer'), ' '.join(str(d.get('user_words') or '').split())[:500], _via(d) == 'claude'
    if answer not in ('yes', 'no', 'undo'):
        raise Bad('answer must be yes, no or undo.')
    if claude and answer != 'yes':
        raise Bad('Only a yes can be recorded here. No and Undo are on the ATS screen.', 403)
    if d.get('confirmed') is not True or (claude and not words):
        raise Bad('Not saved. The admin must say yes to exactly these people first; send confirmed=true and their words in user_words.')
    sc, todo = Screening(conn, co, gid), []
    for it in _items(d, 60):
        p = sc.find(it)
        c = sc.checks.get(p['pid'])
        if ' '.join(str(it.get('name') or '').lower().split()) != p['name'].lower():
            raise Bad('Nothing was saved: card %d is not the person that was shown. Read the check list again.' % p['n'], 409)
        if not c or c['opinion'] != 'wrong_skip':
            raise Bad('Nothing was saved: card %d is not marked as a wrong Skip.' % p['n'], 409)
        if bool(c['decision']) != (answer == 'undo'):
            raise Bad('Nothing was saved: card %d %s.' % (p['n'], 'is decided already' if c['decision'] else 'has no decision to undo'), 409)
        todo.append((p, c))
    _lock(conn)
    for p, c in todo:
        now = conn.execute('SELECT decision, reason, feedback_before FROM sa_checks WHERE id=?', (c['id'],)).fetchone()
        if now['decision'] != c['decision']:
            raise Bad('Nothing was saved: this was just decided by someone else. Reload.', 409)
        before = ''
        if answer == 'yes':
            before = _teach(conn, co, sc, p, now['reason'])
        elif answer == 'undo' and now['feedback_before']:
            b = json.loads(now['feedback_before'])
            conn.execute('UPDATE screen_feedback SET my_verdict=?, reason=?, updated_at=? WHERE company_id=? AND mandate_id=? AND card_hash=?',
                         (b['my_verdict'], b['reason'], ts(), co, sc.m['id'], b['hash']))
        back = answer == 'undo'
        conn.execute('UPDATE sa_checks SET decision=?, decided_by=?, decided_via=?, decided_words=?, decided_at=?, feedback_before=? WHERE id=?',
                     ('' if back else answer, 0 if back else int(real_user_id() or 0), '' if back else _via(d), '' if back else words, '' if back else ts(), before, c['id']))
    conn.commit()
    return {'saved': len(todo), 'answer': answer, 'waiting_for_the_admin': _waiting(conn, co, gid)}


# ══════════════════════════════════════════════════════════════════════════
#  CVs to open
# ══════════════════════════════════════════════════════════════════════════
@bp.route('/screening/<int:gid>/cvs', methods=['POST'])
@_admin
def save_cvs(conn, co, gid):
    d = _body()
    sc, todo = Screening(conn, co, gid), {}
    for it in _items(d, MAX_CVS):
        p = sc.find(it)
        c = sc.checks.get(p['pid'])
        if p['verdict'] in ('skip', 'unknown') and not (c and c['decision'] == 'yes'):
            raise Bad('Card %d is %s. It can be on the list only after the admin said yes to it as a wrong Skip.' % (p['n'], 'Skip' if p['verdict'] == 'skip' else 'without a verdict'), 409)
        if p['pid'] in todo:
            raise Bad('Card %d is on the list twice.' % p['n'])
        todo[p['pid']] = (p, _line(it.get('reason')))
    _lock(conn)
    old = {r['person_id']: r for r in conn.execute("SELECT person_id, opened_by, opened_at FROM sa_cv_list WHERE company_id=? AND group_id=? AND opened_at<>'' ORDER BY id", (co, gid))}
    no = (conn.execute('SELECT MAX(list_no) FROM sa_cv_list WHERE company_id=? AND group_id=?', (co, gid)).fetchone()[0] or 0) + 1
    for i, (p, why) in enumerate(todo.values(), 1):
        o = old.get(p['pid'])
        conn.execute('INSERT INTO sa_cv_list (company_id, group_id, mandate_id, list_no, position, person_id, reason, created_by, via, created_at, opened_by, opened_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                     (co, gid, sc.m['id'], no, i, p['pid'], why, int(real_user_id() or 0), _via(d), ts(), o['opened_by'] if o else 0, o['opened_at'] if o else ''))
    conn.commit()
    got = _cv_list(conn, co, sc)
    return {'saved': len(got), 'list_no': no, 'already_in_ats': [{'n': x['n'], 'name': x['name'], 'in_ats': x['in_ats']} for x in got if x['in_ats']]}


def _cv_list(conn, co, sc):
    """The latest list, with what happened: opened (marked, downloaded, or the CV is in the ATS)."""
    rows = conn.execute('SELECT * FROM sa_cv_list WHERE company_id=? AND group_id=? AND list_no=(SELECT MAX(list_no) FROM sa_cv_list WHERE company_id=? AND group_id=?) ORDER BY position',
                        (co, sc.gid, co, sc.gid)).fetchall()
    rows = [(r, sc.people[r['person_id']]) for r in rows if r['person_id'] in sc.people]
    if not rows:
        return []
    from modules.screen_feedback import MAX_TEXT, card_hash
    cards = {p['n']: sc.card(p) for _r, p in rows}
    ats = _in_ats(conn, co, sc.m['id'], [{'n': n, 'name': c.get('name') or '', 'card': c.get('card') or ''} for n, c in cards.items()])
    added = {l['person_id'] for l in sa_links.linked(conn, co, sc.m['id'], 'AND s.group_id=?', [sc.gid])}
    down = {r[0] for r in conn.execute('SELECT card_hash FROM screen_feedback WHERE company_id=? AND mandate_id=? AND downloaded=1', (co, sc.m['id']))}
    out = []
    for r, p in rows:
        c = cards[p['n']]
        f = _facts(sc, p, c)
        how = 'added to the ATS' if p['pid'] in added else 'downloaded' if card_hash(c.get('name'), (c.get('card') or '')[:MAX_TEXT]) in down else 'marked by you' if r['opened_at'] else ''
        out.append(dict({k: f[k] for k in ('n', 'name', 'title', 'company', 'no_current_job', 'experience', 'city', 'verdict', 'score')}, position=r['position'], reason=r['reason'],
                        opened=how, in_ats=ats.get(p['n'])))
    return out


@bp.route('/screening/<int:gid>/opened', methods=['POST'])
@_admin
def opened(conn, co, gid):
    d = _body()
    if _via(d) == 'claude':
        raise Bad('Only the admin can mark a CV as opened, on the ATS screen.', 403)
    sc = Screening(conn, co, gid)
    p, on = sc.find(d), d.get('opened') is True
    _lock(conn)
    n = conn.execute('UPDATE sa_cv_list SET opened_by=?, opened_at=? WHERE company_id=? AND group_id=? AND person_id=?',
                     (int(real_user_id() or 0) if on else 0, ts() if on else '', co, gid, p['pid'])).rowcount
    if not n:
        raise Bad('This person is not on the list.', 404)
    conn.commit()
    return {'opened': on}


# ══════════════════════════════════════════════════════════════════════════
#  What became of the CVs
# ══════════════════════════════════════════════════════════════════════════
def _number(conn, co, ids):
    ids = [i for i in set(ids) if i]
    return {r['id']: r['number'] for r in conn.execute('SELECT id, number FROM ra_strings WHERE company_id=? AND id IN (%s)' % ','.join('?' * len(ids)), [co] + ids)}


def _reason_of(conn, co, cid, mid):
    """Why this person was rejected, in the words the team saved."""
    from modules.insight_capture import LABELS
    r = conn.execute('SELECT reason_code, detail, client_feedback FROM candidate_reasons WHERE owner_id=? AND candidate_id=? AND mandate_id IN (?,0) ORDER BY id DESC LIMIT 1', (co, cid, mid)).fetchone()
    if not r:
        return ''
    label = next((l[r['reason_code']] for l in LABELS.values() if r['reason_code'] in l), r['reason_code'] or '')
    return ': '.join(x for x in (label, (r['detail'] or r['client_feedback'] or '')[:160]) if x)


def by_string(conn, co, mid, links):
    """Results of each search string: people whose CV was added, and how far they came on THIS job."""
    here = {}
    for c, stages, _moved in reached(conn, co, mid):
        r = conn.execute('SELECT COALESCE(NULLIF(copied_from,0), id) FROM candidates WHERE id=?', (c['id'],)).fetchone()
        here[r[0]] = (c, {s for s, _d in stages})
    nums, out = _number(conn, co, [l['string_id'] for l in links]), {}
    for l in links:
        x = out.setdefault(l['string_id'] or 0, {'string': nums.get(l['string_id'], 'String not recorded'), 'seen': set(), 'cvs_added': 0, 'shared': 0, 'shortlisted': 0,
                                                'selected': 0, 'rejected': 0, 'reasons': {}, 'without_reason': 0, 'not_on_this_job_now': 0, 'good': 0, 'wrong': 0})
        if l['root'] in x['seen']:
            continue
        x['seen'].add(l['root'])
        x['cvs_added'] += 1
        if l['cv_result'] in ('good', 'wrong'):
            x[l['cv_result']] += 1
        if l['root'] not in here:
            x['not_on_this_job_now'] += 1
            continue
        c, stages = here[l['root']]
        for k, group in (('shared', SUBMITTED), ('shortlisted', SHORTLISTED), ('selected', SELECTED)):
            x[k] += bool(stages & group)
        if (c['stage'] or '').strip().lower() in REJECTED:
            x['rejected'] += 1
            why = _reason_of(conn, co, c['id'], mid).split(':')[0]
            if why:
                x['reasons'][why] = x['reasons'].get(why, 0) + 1
            else:
                x['without_reason'] += 1
    return [{k: v for k, v in x.items() if k != 'seen'} for _s, x in sorted(out.items(), key=lambda i: -i[0])]


@bp.route('/mandate/<int:mid>/cvs', methods=['GET'])
@_admin
def cvs(conn, co, mid):
    """CVs added after a Naukri screening of this mandate: what the card said, the profile now, stage and reason, results per search string."""
    job(conn, co, mid)
    sa_links.work(conn, co)
    a, more, args = request.args, '', []
    for k, col in (('string_id', 's.string_id'), ('analysis_id', 's.group_id')):
        if a.get(k) not in (None, ''):
            more += ' AND %s=?' % col
            args.append(_int(a.get(k)))
    links, offset = sa_links.linked(conn, co, mid, more, args), max(0, _int(a.get('offset')))
    nums = _number(conn, co, [l['string_id'] for l in links])
    not_sure = sa_links.unsure(conn, co, mid)
    out = {'mandate_id': mid, 'total': len(links), 'by_string': by_string(conn, co, mid, links), 'source_not_confirmed': len(not_sure), 'offset': offset}
    rows, size = [], _size(out)
    for l in links[offset:offset + 20]:
        r = conn.execute('SELECT cards FROM ext_screen_runs WHERE id=? AND company_id=?', (l['run_id'], co)).fetchone()
        c = (json.loads(r['cards'] or '[]') if r else [{}] * (l['card_no'] + 1))[l['card_no']]
        # the person's row on this job, if there is one: that is where the stage counts
        now = conn.execute('SELECT c.id, c.stage, c.mandate_id, m.role FROM candidates c LEFT JOIN mandates m ON m.id=c.mandate_id WHERE c.owner_id=? AND (c.id=? OR c.copied_from=?) '
                           'ORDER BY c.mandate_id=? DESC, c.id=? DESC LIMIT 1', (co, l['root'], l['root'], mid, l['candidate_id'])).fetchone()
        chk = conn.execute('SELECT opinion, reason, decision FROM sa_checks WHERE company_id=? AND group_id=? AND person_id=?', (co, l['group_id'], l['person_id'])).fetchone()
        on = conn.execute('SELECT 1 FROM sa_cv_list WHERE company_id=? AND group_id=? AND person_id=?', (co, l['group_id'], l['person_id'])).fetchone()
        x = {'link_id': l['id'], 'candidate_id': now['id'] if now else l['candidate_id'], 'name': l['name'], 'title': l['designation'] or '', 'company': l['company'] or '',
             'experience': l['experience'], 'city': l['location'] or '', 'added_at': l['added_at'][:10], 'stage': now['stage'] if now else l['stage'],
             'job_now': '' if now and now['mandate_id'] == mid else (now['role'] or '') if now else '',
             'rejected_because': _reason_of(conn, co, now['id'], mid) if now and (now['stage'] or '').strip().lower() in REJECTED else '',
             'string': nums.get(l['string_id'], 'String not recorded'), 'analysis_id': l['group_id'], 'linked_because': l['how'],
             'card': {'verdict': l['verdict'], 'score': l['score'], 'ai_reason': str(c.get('reason') or '')[:200], 'text': _short(c.get('card'))},
             'check': _check_out(chk), 'on_cv_list': bool(on), 'result': l['cv_result'], 'result_reason': l['cv_reason']}
        size += _size(x)
        if rows and size > PAGE_CHARS:
            break
        rows.append(x)
    end = offset + len(rows)
    return dict(out, cvs=rows, left=max(0, len(links) - end), next_offset=end if rows and end < len(links) else None)


@bp.route('/cvs/<int:lid>/result', methods=['POST'])
@_admin
def cv_result(conn, co, lid):
    d = _body()
    res = d.get('result')
    if res not in ('good', 'wrong', 'unsure'):
        raise Bad('result must be good, wrong or unsure.')
    why = _line(d.get('reason'))
    _lock(conn)
    l = conn.execute('SELECT status FROM sa_links WHERE id=? AND company_id=?', (lid, co)).fetchone()
    if not l:
        raise Bad('Not found.', 404)
    if l['status'] != 'linked':
        raise Bad('The source of this CV is not confirmed yet. The admin confirms it on the ATS screen.', 409)
    conn.execute('UPDATE sa_links SET cv_result=?, cv_reason=?, cv_by=?, cv_via=?, cv_at=? WHERE id=?', (res, why, int(real_user_id() or 0), _via(d), ts(), lid))
    conn.commit()
    return {'link_id': lid, 'result': res, 'reason': why}


# ══════════════════════════════════════════════════════════════════════════
#  The screen
# ══════════════════════════════════════════════════════════════════════════
@bp.route('/mandate/<int:mid>', methods=['GET'])
@_admin
def for_mandate(conn, co, mid):
    """Screening check of one mandate: latest screenings, CVs to open, wrong Skips waiting, people already in the ATS, results per string."""
    job(conn, co, mid)
    sa_links.work(conn, co)
    runs = [dict(r) for r in conn.execute('SELECT r.group_id AS analysis_id, MIN(r.created_at) AS started_at, SUM(r.n_cards) AS cards, MAX(r.string_id) AS string_id FROM ext_screen_runs r '
                                          'WHERE r.company_id=? AND r.mandate_id=? GROUP BY r.group_id ORDER BY r.group_id DESC LIMIT 20', (co, mid))]
    nums = _number(conn, co, [r['string_id'] for r in runs])
    for r in runs:
        r['string'] = nums.get(r.pop('string_id'), '')
    links = sa_links.linked(conn, co, mid)
    out = {'screenings': runs, 'by_string': by_string(conn, co, mid, links), 'source_not_confirmed': sa_links.unsure(conn, co, mid), 'screening': None}
    gid = _int(request.args.get('analysis_id')) or (runs[0]['analysis_id'] if runs else 0)
    if not gid:
        return out
    sc = Screening(conn, co, gid)
    if sc.m['id'] != mid:
        raise Bad('Screening not found.', 404)
    warn, unknown = sc.warning()
    cards = []
    for rid in sorted({p['run'] for p in sc.people.values()}):         # one batch in memory at a time
        batch = json.loads(conn.execute('SELECT cards FROM ext_screen_runs WHERE id=?', (rid,)).fetchone()['cards'] or '[]')
        cards += [{'n': p['n'], 'name': p['name'], 'card': batch[p['no']].get('card') or ''} for p in sc.people.values() if p['run'] == rid]
    ats = _in_ats(conn, co, mid, cards)
    wrong = []
    for pid, c in sc.checks.items():
        if c['opinion'] == 'wrong_skip' and pid in sc.people:
            p = sc.people[pid]
            f = _facts(sc, p, sc.card(p))
            wrong.append(dict({k: f[k] for k in ('n', 'name', 'title', 'company', 'no_current_job', 'experience', 'ctc', 'city', 'verdict', 'score', 'ai_reason')}, reason=c['reason'], decision=c['decision'],
                              decided_at=c['decided_at'], decided_words=c['decided_words'], decided_via=c['decided_via'], in_ats=ats.get(p['n'])))
    wrong.sort(key=lambda x: (x['decision'] != '', -(x['score'] or 0)))
    tally = {o: sum(1 for c in sc.checks.values() if c['opinion'] == o) for o in OPINIONS}
    known = [dict(ats[p['n']], n=p['n'], name=p['name'], verdict=p['verdict']) for p in sorted(sc.people.values(), key=lambda p: -(p['score'] or 0)) if p['n'] in ats]
    out['screening'] = {'analysis_id': gid, 'counts': sc.counts(sc.pick()), 'opinions': tally, 'warning': warn, 'note': unknown, 'wrong_skips': wrong,
                        'cv_list': _cv_list(conn, co, sc), 'in_ats': known[:100], 'in_ats_total': len(known)}
    return out


_FORCED = re.compile(r'Breaks your rule|CTC above budget \(|Wrong kind of role for this job')


@bp.route('/score-effect', methods=['GET'])
@_admin
def score_effect(conn, co):
    """Read only: saved cards that show no current job, and which verdicts would differ if the last job did not count as the current one."""
    def verdict(cls, base, forced):
        total = base + cf.COMPANY_POINTS[cls]
        if forced or cls == 'avoid':
            return 'skip', min(total, cf.MAYBE_AT - 1)
        return 'open' if total >= cf.OPEN_AT else 'maybe' if total >= cf.MAYBE_AT else 'skip', total

    lists, seen, moves, rows = {}, set(), {}, []
    n = dict(cards=0, different_cards=0, no_current_job=0, other_company_class=0, score_changes=0, verdict_changes=0, skipped_by_a_current_company_rule=0)
    for r in conn.execute('SELECT id, group_id, mandate_id, cards FROM ext_screen_runs WHERE company_id=? ORDER BY id DESC', (co,)):
        mid = r['mandate_id']
        if mid not in lists:
            m = conn.execute('SELECT id, client, role FROM mandates WHERE id=? AND owner_id=?', (mid, co)).fetchone()
            lists[mid] = (_companies(conn, co, m), m['role'] or '') if m else (None, '')
        for c in json.loads(r['cards'] or '[]'):
            n['cards'] += 1
            text = c.get('card') or ''
            key = (mid, hashlib.sha1(' '.join(text.split()).encode()).digest())
            if key in seen or not lists[mid][0]:             # the same card again: only its latest screening
                continue
            seen.add(key)
            n['different_cards'] += 1
            if not cf.previous_only(text):
                continue
            n['no_current_job'] += 1
            reason, parts = str(c.get('reason') or ''), c.get('parts') or {}
            by_rule = 'Breaks your rule' in reason and 'current' in reason.lower()
            n['skipped_by_a_current_company_rule'] += by_rule
            a, b = cf.company_class(text, lists[mid][0]), cf.company_class(text, lists[mid][0], last_job_is_past=True)
            n['other_company_class'] += a[0] != b[0]
            if a[0] == b[0] and not by_rule:
                continue
            old = new = None
            if parts:
                base, forced = sum(v for k, v in parts.items() if k != 'company'), bool(_FORCED.search(reason))
                # role, domain and core are stored as marks: turn them into points as combine() does
                base += (parts.get('role') or 0) * 6 + (parts.get('domain') or 0) * 5 + (parts.get('core') or 0) * 5
                old, new = verdict(a[0], base, forced), verdict(b[0], base, forced)
                n['score_changes'] += old[1] != new[1]
                if old[0] != new[0]:
                    n['verdict_changes'] += 1
                    k = '%s to %s' % (old[0], new[0])
                    moves[k] = moves.get(k, 0) + 1
            if by_rule or (old and old[0] != new[0]):
                rows.append({'analysis_id': r['group_id'], 'job': lists[mid][1], 'name': str(c.get('name') or '')[:80], 'last_job': ra_people.person_of(c)['company'],
                             'was': '%s %s' % (c.get('verdict'), c.get('score')), 'now': '%s %s' % old if old else '', 'would_be': '%s %s' % new if new else '',
                             'by_rule': by_rule, 'ai_reason': reason[:160]})
    return dict(n, verdicts=moves, examples=rows[:40])


@pages.route('/sa-ui.js')
def sa_ui_js():
    with open(os.path.join(ROOT, 'sa-ui.js'), encoding='utf-8') as fh:
        return Response(fh.read(), mimetype='application/javascript', headers={'Cache-Control': 'no-cache'})
