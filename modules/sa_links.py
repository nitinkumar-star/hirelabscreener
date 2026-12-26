"""
Where a CV came from (Screening Agent, Wave 1)

When a CV is added to the ATS after a Naukri screening, this links the candidate
to the person of the screened card (ra_people), and through the card to the
screening and the search string. The string is read from the card each time, so
correcting a screening's string corrects this too.

  new      a CV was just added; not compared yet
  linked   surely the same person, or the admin chose the card
  unsure   "source not confirmed": the admin chooses. Never guessed.
  none     no screened card carries this name

Surely the same = the full name agrees AND the employer agrees (now, or an
earlier one in the CV) AND the experience fits (or the city, when the experience
is not known) AND the card was screened at most 60 days before the CV came AND
nobody else fits as well.

Only CVs added by hand, by upload or by the extension count: a LinkedIn capture,
an e-mail or a job application did not come from a Naukri search.

A link belongs to the person: it stays when they are copied or moved to another
job. note_cv() runs inside the transaction that adds the CV and can never break
it. The comparing happens later, when a Screening check is opened.

Routes (company admins only)
  POST /api/sa/links/<id>/choose    {"person_id": 12}   (0 = not from a screening)
  GET  /api/sa/links/old            what linking the older candidates would give
  POST /api/sa/links/old            {"confirmed": true}
"""

import datetime
import json

from flask import Blueprint

from modules import ra_people, register_migration
from modules.ra_search import Bad, _admin, _body, _int, _lock, _via
from modules.shared import real_user_id, ts

bp = Blueprint('sa_links', __name__, url_prefix='/api/sa')

LINK_DAYS = 60
MAX_CHOICES = 6
CHANNELS = ('', 'naukri', 'manual')          # source_channel of a CV that may come from a Naukri search
SOURCES = ('Naukri', 'a newer CV')           # the same for a CV that updates a known person (one_person.absorb)


@register_migration
def migrate(conn):
    for sql in (
        '''CREATE TABLE IF NOT EXISTS sa_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL,
            candidate_id INTEGER NOT NULL, mandate_id INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'new', how TEXT DEFAULT '',
            person_id INTEGER DEFAULT 0, run_id INTEGER DEFAULT 0, card_no INTEGER DEFAULT 0,
            choices TEXT DEFAULT '[]', added_at TEXT DEFAULT '', decided_by INTEGER DEFAULT 0, decided_at TEXT DEFAULT '',
            cv_result TEXT DEFAULT '', cv_reason TEXT DEFAULT '', cv_by INTEGER DEFAULT 0, cv_via TEXT DEFAULT '', cv_at TEXT DEFAULT '',
            UNIQUE (company_id, candidate_id, mandate_id)
        )''',
        'CREATE INDEX IF NOT EXISTS idx_sa_links_status ON sa_links(company_id, status, mandate_id)',
        'CREATE INDEX IF NOT EXISTS idx_sa_links_card ON sa_links(run_id, card_no)',
    ):
        conn.execute(sql)
    conn.commit()


# ══════════════════════════════════════════════════════════════════════════
#  Called while a CV is added (one_person.py). Must never break that.
# ══════════════════════════════════════════════════════════════════════════
def note_cv(conn, cid, source=None):
    """Remember that a CV came in. The caller commits. source: only for a known person whose profile was updated."""
    try:
        r = conn.execute('SELECT owner_id, mandate_id, source_channel FROM candidates WHERE id=?', (cid,)).fetchone()
        if not r or (source not in SOURCES if source is not None else (r['source_channel'] or '').strip().lower() not in CHANNELS):
            return
        conn.execute("INSERT INTO sa_links (company_id, candidate_id, mandate_id, added_at) VALUES (?,?,?,?) "
                     "ON CONFLICT(company_id, candidate_id, mandate_id) DO UPDATE SET status='new', added_at=excluded.added_at WHERE status='none'",
                     (int(r['owner_id'] or 0), cid, int(r['mandate_id'] or 0), ts()))
    except Exception as e:
        print('[sa-links] CV of candidate %s not noted: %s: %s' % (cid, type(e).__name__, e))


def on_delete(conn, cid, other=0):
    """A candidate row goes away: the link moves to the person's other row, or goes too."""
    try:
        if other:
            conn.execute('UPDATE OR IGNORE sa_links SET candidate_id=? WHERE candidate_id=?', (other, cid))
        conn.execute('DELETE FROM sa_links WHERE candidate_id=?', (cid,))
    except Exception as e:
        print('[sa-links] links of candidate %s not moved: %s: %s' % (cid, type(e).__name__, e))


# ══════════════════════════════════════════════════════════════════════════
#  Comparing
# ══════════════════════════════════════════════════════════════════════════
class People:
    """The people seen on Naukri pages, found by the words of their name."""

    def __init__(self, conn, co):
        self.by_word = {}
        for r in conn.execute('SELECT id, name_key, company, location, experience, last_seen FROM ra_people WHERE company_id=?', (co,)):
            for w in set(r['name_key'].split()):
                self.by_word.setdefault(w, []).append(r)

    def named(self, key):
        """People with this name; "Rahul Sharma" also finds "Rahul Kumar Sharma"."""
        mine, out = set(key.split()), {}
        for w in mine:
            for r in self.by_word.get(w, ()):
                other = set(r['name_key'].split())
                if r['name_key'] == key or (min(len(mine), len(other)) >= 2 and (mine <= other or other <= mine)):
                    out[r['id']] = r
        return list(out.values())


def _same_person(c, firms, p, seen):
    """The name agrees already."""
    now = ra_people._same_employer(p['company'], c['company'])
    if not now and not any(ra_people._same_employer(p['company'], f) for f in firms):
        return False
    exp = float(c['experience'] or 0)
    known = exp > 0 and p['experience'] is not None
    gap = abs(exp - p['experience'] - ra_people._years(c['added_at'], seen)) if known else None
    city = ra_people._same_city(p['location'], c['location'])
    if len(p['name_key'].split()) < 2:                     # only "Rahul": everything must agree
        return now and known and gap <= 1 and city
    return gap <= (2 if now else 1) if known else (now and city)


def _days(a, b):
    return (datetime.datetime.fromisoformat(a[:19]) - datetime.datetime.fromisoformat(b[:19])).total_seconds() / 86400.0


def match(conn, co, people, c):
    """c: id, name, company, experience, location, mandate_id, added_at.
    Returns (status, how, chosen card, cards to choose from); a card is (person id, run id, card number)."""
    from modules.naukri_screen import norm_name
    sure, late, named = [], [], []
    for p in people.named(norm_name(c['name'])):
        s = conn.execute('SELECT run_id, card_no, mandate_id, seen_at FROM ra_sightings WHERE company_id=? AND person_id=? AND seen_at<=? '
                         'ORDER BY mandate_id=? DESC, run_id DESC, card_no LIMIT 1', (co, p['id'], c['added_at'], c['mandate_id'])).fetchone()
        if not s:
            continue                                       # seen only after the CV came
        card, old = (p['id'], s['run_id'], s['card_no']), _days(c['added_at'], s['seen_at']) > LINK_DAYS
        firms = [r[0] for r in conn.execute("SELECT company FROM work_history WHERE candidate_id=? AND COALESCE(company,'')<>''", (c['id'],))]
        if _same_person(c, firms, p, s['seen_at']):
            (late if old else sure).append(card)
        elif not old and s['mandate_id'] == c['mandate_id']:   # the same name on another job is only noise
            named.append(card)
    if len(sure) == 1:
        return 'linked', 'name, employer and experience agree', sure[0], []
    if sure:
        return 'unsure', 'more than one person fits', None, sure[:MAX_CHOICES]
    if late:
        return 'unsure', 'screened more than %d days before the CV' % LINK_DAYS, None, late[:MAX_CHOICES]
    if named:
        return 'unsure', 'only the name agrees', None, named[:MAX_CHOICES]
    return 'none', '', None, []


def _save(conn, lid, got):
    status, how, card, choices = got
    p, r, n = card or (0, 0, 0)
    conn.execute("UPDATE sa_links SET status=?, how=?, person_id=?, run_id=?, card_no=?, choices=? WHERE id=? AND status='new'",
                 (status, how, p, r, n, json.dumps(choices), lid))


def work(conn, co, limit=300):
    """Compare the CVs that came in since the last time. Never raises."""
    try:
        rows = conn.execute('SELECT l.id AS lid, l.mandate_id, l.added_at, c.id, c.name, c.company, c.experience, c.location FROM sa_links l '
                            "JOIN candidates c ON c.id=l.candidate_id WHERE l.company_id=? AND l.status='new' ORDER BY l.id LIMIT ?", (co, limit)).fetchall()
        if not rows or ra_people.pending(conn, 1, co):     # some screened people are not saved yet: later
            return
        people = People(conn, co)
        got = [(r['lid'], match(conn, co, people, r)) for r in rows]
        _lock(conn)
        for lid, g in got:
            _save(conn, lid, g)
        conn.commit()
    except Exception as e:
        conn.rollback()
        print('[sa-links] comparing paused: %s: %s' % (type(e).__name__, e))


# ══════════════════════════════════════════════════════════════════════════
#  Reading
# ══════════════════════════════════════════════════════════════════════════
def linked(conn, co, mid, more='', args=()):
    """Linked CVs whose card was screened for this job, newest first."""
    return conn.execute(
        'SELECT l.*, s.string_id, s.group_id, s.verdict, s.score, c.name, c.designation, c.company, c.experience, c.location, c.stage, '
        'c.mandate_id AS job_now, COALESCE(NULLIF(c.copied_from,0), c.id) AS root FROM sa_links l '
        'JOIN ra_sightings s ON s.run_id=l.run_id AND s.card_no=l.card_no JOIN candidates c ON c.id=l.candidate_id AND c.owner_id=l.company_id '
        "WHERE l.company_id=? AND l.status='linked' AND s.mandate_id=? " + more + ' ORDER BY l.id DESC', [co, mid] + list(args)).fetchall()


def unsure(conn, co, mid):
    """CVs of this job whose source is not confirmed, with the cards to choose from."""
    out = []
    for l in conn.execute("SELECT l.id, l.candidate_id, l.how, l.choices, l.added_at, c.name, c.designation, c.company, c.experience, c.location FROM sa_links l "
                          "JOIN candidates c ON c.id=l.candidate_id WHERE l.company_id=? AND l.mandate_id=? AND l.status='unsure' ORDER BY l.id DESC LIMIT 50", (co, mid)).fetchall():
        cards = []
        for pid, rid, _n in json.loads(l['choices'] or '[]'):
            p = conn.execute('SELECT id AS person_id, name, title, company, experience, location FROM ra_people WHERE id=? AND company_id=?', (pid, co)).fetchone()
            r = conn.execute('SELECT created_at FROM ext_screen_runs WHERE id=?', (rid,)).fetchone()
            if p:
                cards.append(dict(p, screened_at=r['created_at'] if r else ''))
        out.append(dict({k: l[k] for k in ('candidate_id', 'name', 'company', 'experience', 'location', 'added_at')},
                        link_id=l['id'], title=l['designation'] or '', why=l['how'], cards=cards))
    return out


# ══════════════════════════════════════════════════════════════════════════
#  Routes
# ══════════════════════════════════════════════════════════════════════════
@bp.route('/links/<int:lid>/choose', methods=['POST'])
@_admin
def choose(conn, co, lid):
    d = _body()
    if _via(d) == 'claude':
        raise Bad('Only the admin can confirm where a CV came from, on the ATS screen.', 403)
    if 'person_id' not in d:
        raise Bad('person_id is required (0 = not from a screening).')
    pid = _int(d.get('person_id'))
    _lock(conn)
    l = conn.execute('SELECT * FROM sa_links WHERE id=? AND company_id=?', (lid, co)).fetchone()
    if not l:
        raise Bad('Not found.', 404)
    if l['status'] != 'unsure':
        raise Bad('This CV is decided already.', 409)
    card = next((x for x in json.loads(l['choices'] or '[]') if x[0] == pid), None) if pid else [0, 0, 0]
    if not card:
        raise Bad('Choose one of the shown people.')
    conn.execute('UPDATE sa_links SET status=?, how=?, person_id=?, run_id=?, card_no=?, decided_by=?, decided_at=? WHERE id=?',
                 ('linked' if pid else 'none', 'chosen by the admin' if pid else 'the admin said: not from a screening', *card, int(real_user_id() or 0), ts(), lid))
    conn.commit()
    return {'status': 'linked' if pid else 'none'}


def _old(conn, co):
    """[(candidate, result)] for people who came into the ATS before this existed. Reads only."""
    if ra_people.pending(conn, 1, co):
        raise Bad('Old screenings are still being loaded. Try again in a few minutes.', 409)
    first = conn.execute('SELECT MIN(seen_at) FROM ra_sightings WHERE company_id=?', (co,)).fetchone()[0]
    if not first:
        return []
    people, out, seen = People(conn, co), [], set()
    # the person's FIRST record says when they came in; a later copy to another job is not a new CV
    for c in conn.execute('SELECT id, name, company, experience, location, mandate_id, created_at AS added_at, source_channel, '
                          'COALESCE(NULLIF(copied_from,0), id) AS root FROM candidates WHERE owner_id=? ORDER BY created_at, id', (co,)).fetchall():
        if c['root'] in seen:
            continue
        seen.add(c['root'])
        if (c['added_at'] or '') < first or (c['source_channel'] or '').strip().lower() not in CHANNELS:
            continue
        if conn.execute('SELECT 1 FROM sa_links WHERE company_id=? AND candidate_id=?', (co, c['id'])).fetchone():
            continue
        got = match(conn, co, people, c)
        if got[0] != 'none':
            out.append((c, got))
    return out


@bp.route('/links/old', methods=['GET'])
@_admin
def old_count(conn, co):
    """How many older candidates can be linked to a screened Naukri card. Saves nothing."""
    got = _old(conn, co)
    return {'linked': sum(1 for _c, g in got if g[0] == 'linked'), 'unsure': sum(1 for _c, g in got if g[0] == 'unsure')}


@bp.route('/links/old', methods=['POST'])
@_admin
def old_save(conn, co):
    d = _body()
    if _via(d) == 'claude' or d.get('confirmed') is not True:
        raise Bad('Only the admin can start this, on the ATS screen, after seeing the count.', 403)
    n = {'linked': 0, 'unsure': 0}
    got = _old(conn, co)
    for i in range(0, len(got), 200):                      # short transactions
        _lock(conn)
        for c, g in got[i:i + 200]:
            cur = conn.execute('INSERT OR IGNORE INTO sa_links (company_id, candidate_id, mandate_id, added_at) VALUES (?,?,?,?)',
                               (co, c['id'], c['mandate_id'], c['added_at']))
            if cur.rowcount:
                _save(conn, cur.lastrowid, g)
                n[g[0]] += 1
        conn.commit()
    return n
