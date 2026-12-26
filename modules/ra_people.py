"""
People seen in Naukri screenings (Research Agent, Wave 1)

One light record per person: name, current company, title, previous company,
location, experience, key skills, first and last seen. NEVER a phone number or
an e-mail address (the card text is redacted before it gets here, and redacted
again below). Every screened card is one "sighting", linked to its screening
batch and through that to the search string.

Same person = the same full name (or one name inside the other, two or more
words), the same current company, AND an experience that fits; when a card has
no experience, the same city. When only the name matches, a new record is made
and marked "possibly the same": records are never merged on a name alone.

New / repeat is worked out when it is read, by comparing batch numbers, so it
stays right when a search link is corrected or old screenings are loaded later.

Old screenings are loaded by a small background loop, a few batches at a time.
The same loop picks up any batch whose people could not be saved live.
"""

import datetime
import hashlib
import json
import os
import sys
import threading
import time

from modules import register_migration
from modules.shared import get_db

KINDS = ('new', 'repeat', 'possible')
LOAD_BATCH = 5
_started = False


@register_migration
def migrate(conn):
    for sql in (
        '''CREATE TABLE IF NOT EXISTS ra_people (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER NOT NULL,
            name TEXT DEFAULT '', name_key TEXT DEFAULT '',
            company TEXT DEFAULT '', title TEXT DEFAULT '', previous_company TEXT DEFAULT '',
            location TEXT DEFAULT '', experience REAL, key_skills TEXT DEFAULT '',
            card_hash TEXT DEFAULT '', maybe_same_as INTEGER DEFAULT 0,
            first_run INTEGER DEFAULT 0, last_run INTEGER DEFAULT 0,
            first_seen TEXT DEFAULT '', last_seen TEXT DEFAULT ''
        )''',
        'CREATE INDEX IF NOT EXISTS idx_ra_people_key ON ra_people(company_id, name_key)',
        '''CREATE TABLE IF NOT EXISTS ra_people_words (
            company_id INTEGER NOT NULL, word TEXT NOT NULL, person_id INTEGER NOT NULL,
            PRIMARY KEY (company_id, word, person_id)
        )''',
        '''CREATE TABLE IF NOT EXISTS ra_sightings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER NOT NULL, person_id INTEGER NOT NULL,
            run_id INTEGER NOT NULL, card_no INTEGER NOT NULL,
            group_id INTEGER DEFAULT 0, mandate_id INTEGER DEFAULT 0, string_id INTEGER DEFAULT 0,
            verdict TEXT DEFAULT '', score REAL, seen_at TEXT DEFAULT '',
            UNIQUE (run_id, card_no)
        )''',
        'CREATE INDEX IF NOT EXISTS idx_ra_sight_string ON ra_sightings(company_id, string_id, person_id, run_id, verdict)',
        'CREATE INDEX IF NOT EXISTS idx_ra_sight_group ON ra_sightings(company_id, group_id, person_id, run_id, verdict)',
        'CREATE INDEX IF NOT EXISTS idx_ra_sight_person ON ra_sightings(person_id, mandate_id, run_id)',
        # which screening batches already have their people saved
        'CREATE TABLE IF NOT EXISTS ra_runs_done (run_id INTEGER PRIMARY KEY, done_at TEXT DEFAULT \'\')',
    ):
        conn.execute(sql)
    conn.commit()
    try:
        fix_cities(conn)
    except Exception as e:                             # only the shown city: never stop the start
        conn.rollback()
        print('[ra-people] cities not corrected: %s' % e)


def fix_cities(conn):
    """Earlier versions saved a Naukri page label ("ai_text") as the city. Read it again from the last card."""
    bad = "p.location IN ('ai_text','Hidden gem','Trending','Actively applying')"
    runs = {}
    for r in conn.execute('SELECT p.id, (SELECT s.run_id*1000+s.card_no FROM ra_sightings s WHERE s.person_id=p.id ORDER BY s.run_id DESC, s.card_no DESC LIMIT 1) AS at '
                          'FROM ra_people p WHERE ' + bad).fetchall():
        runs.setdefault((r['at'] or 0) // 1000, []).append((r['id'], (r['at'] or 0) % 1000))
    for rid, people in runs.items():                   # one batch in memory at a time, one short write each
        row = conn.execute('SELECT cards FROM ext_screen_runs WHERE id=?', (rid,)).fetchone()
        cards = json.loads(row['cards'] or '[]') if row else []
        conn.executemany('UPDATE ra_people SET location=? WHERE id=?',
                         [(person_of(cards[n])['location'] if n < len(cards) else '', pid) for pid, n in people])
        conn.commit()


# ══════════════════════════════════════════════════════════════════════════
#  Reading one card
# ══════════════════════════════════════════════════════════════════════════
def person_of(card):
    """The light record of one saved card ({'name','card','facts',...})."""
    from modules import naukri_screen as ns
    from modules.screen_page import card_fields, _title_company
    text = ns.redact(card.get('card') or '')
    f = card_fields(text, card.get('name'))
    facts = card.get('facts') or {}
    clean = lambda v, n: ns.redact(' '.join(str(v or '').split()))[:n]
    p_title, p_company = _title_company(f['previous'])
    prev = p_company or f['previous']
    if f['previous_only']:                             # no current job on the card: the last known one describes the person
        f['current_title'], f['current_company'] = p_title, p_company
    name = clean(f['name'], 80)
    exp = facts.get('exp') if facts.get('exp') is not None else f['experience']
    return {'name': name, 'name_key': ns.norm_name(name), 'company': clean(f['current_company'] or facts.get('company_name'), 100),
            'title': clean(f['current_title'], 100), 'no_current_job': f['previous_only'], 'previous_company': clean(prev, 100), 'location': clean(f['location'], 80),
            'experience': float(exp) if isinstance(exp, (int, float)) else None,
            'key_skills': clean(', '.join(f['key_skills']), 300),
            'card_hash': hashlib.sha1(' '.join(text.lower().split()).encode('utf-8')).hexdigest() if text else ''}


def _years(a, b):
    try:
        d = datetime.datetime.fromisoformat(a[:19]) - datetime.datetime.fromisoformat(b[:19])
        return d.days / 365.25
    except Exception:
        return 0


def _same_employer(a, b):
    from modules.match_text import same_company
    return bool(a and b) and (same_company(a, b) or same_company(b, a))


def _same_city(a, b):
    from modules.match_text import city, split_places
    x, y = ({city(p) for p in split_places(v)} - {'', 'india'} for v in (a, b))
    return bool(x & y)


def _confirmed(p, old, seen_at):
    """The name already agrees: is it surely the same person?"""
    if p['card_hash'] and p['card_hash'] == old['card_hash']:
        return True
    if not _same_employer(p['company'], old['company']):
        return False
    known = p['experience'] is not None and old['experience'] is not None
    fits = known and abs((p['experience'] - old['experience']) - _years(seen_at, old['last_seen'])) <= 1
    if len(p['name_key'].split()) < 2:                 # only "Rahul": ask for both
        return fits and _same_city(p['location'], old['location'])
    return fits if known else _same_city(p['location'], old['location'])


def _find(conn, co, p, seen_at):
    """(person id or 0, id of someone who may be the same or 0)"""
    words = p['name_key'].split()
    if not words:
        return 0, 0
    rows = conn.execute('SELECT * FROM ra_people WHERE company_id=? AND name_key=? ORDER BY id', (co, p['name_key'])).fetchall()
    if len(words) >= 2:                                # "Rahul Sharma" / "Rahul Kumar Sharma"
        near = conn.execute('SELECT person_id FROM ra_people_words WHERE company_id=? AND word IN (%s) GROUP BY person_id '
                            'HAVING COUNT(*)>=2' % ','.join('?' * len(words)), [co] + words).fetchall()
        have, mine = {r['id'] for r in rows}, set(words)
        ids = [r['person_id'] for r in near if r['person_id'] not in have]
        for x in range(0, len(ids), 400):
            part = ids[x:x + 400]
            for r in conn.execute('SELECT * FROM ra_people WHERE id IN (%s) ORDER BY id' % ','.join('?' * len(part)), part):
                other = set(r['name_key'].split())
                if mine <= other or other <= mine:
                    rows.append(r)
    for r in rows:
        if _confirmed(p, r, seen_at):
            return r['id'], 0
    return 0, (rows[0]['maybe_same_as'] or rows[0]['id']) if rows else 0


# ══════════════════════════════════════════════════════════════════════════
#  Saving
# ══════════════════════════════════════════════════════════════════════════
_FIELDS = ('company', 'title', 'previous_company', 'location', 'experience', 'key_skills', 'card_hash')


def _put(conn, co, p, run_id, seen_at):
    pid, maybe = _find(conn, co, p, seen_at)
    if pid:
        old = conn.execute('SELECT first_run, last_run, first_seen, last_seen FROM ra_people WHERE id=?', (pid,)).fetchone()
        if run_id >= old['last_run']:                  # the newest card describes the person
            new = {k: p[k] for k in _FIELDS if p[k] not in ('', None)}
            sets = ''.join(', %s=?' % k for k in new)
            conn.execute('UPDATE ra_people SET last_run=?, last_seen=?' + sets + ' WHERE id=?',
                         [run_id, seen_at] + list(new.values()) + [pid])
        if run_id < old['first_run']:
            conn.execute('UPDATE ra_people SET first_run=?, first_seen=? WHERE id=?', (run_id, seen_at, pid))
        return pid
    cur = conn.execute('INSERT INTO ra_people (company_id, name, name_key, maybe_same_as, first_run, last_run, first_seen, last_seen, '
                       + ', '.join(_FIELDS) + ') VALUES (' + ','.join('?' * (8 + len(_FIELDS))) + ')',
                       [co, p['name'], p['name_key'], maybe, run_id, run_id, seen_at, seen_at] + [p[k] for k in _FIELDS])
    conn.executemany('INSERT OR IGNORE INTO ra_people_words (company_id, word, person_id) VALUES (?,?,?)',
                     [(co, w, cur.lastrowid) for w in set(p['name_key'].split())])
    return cur.lastrowid


def save_people(conn, run_id, cards=None):
    """Save the people of one screening batch, once. One short transaction."""
    r = conn.execute('SELECT company_id, created_at%s FROM ext_screen_runs WHERE id=?'
                     % (', cards' if cards is None else ''), (run_id,)).fetchone()
    if not r:
        return
    if cards is None:
        cards = json.loads(r['cards'] or '[]')
    people = [(n, c, person_of(c)) for n, c in enumerate(cards)]
    conn.commit()
    conn.execute('BEGIN IMMEDIATE')
    try:
        if not conn.execute('SELECT 1 FROM ra_runs_done WHERE run_id=?', (run_id,)).fetchone():
            # read again inside the lock: the link may have been corrected meanwhile
            w = conn.execute('SELECT group_id, mandate_id, string_id FROM ext_screen_runs WHERE id=?', (run_id,)).fetchone()
            for n, c, p in people:
                pid = _put(conn, r['company_id'], p, run_id, r['created_at'])
                conn.execute('INSERT OR IGNORE INTO ra_sightings (company_id, person_id, run_id, card_no, group_id, mandate_id, '
                             'string_id, verdict, score, seen_at) VALUES (?,?,?,?,?,?,?,?,?,?)',
                             (r['company_id'], pid, run_id, n, w['group_id'], w['mandate_id'], w['string_id'] or 0,
                              c.get('verdict') or 'unknown', c.get('score'), r['created_at']))
            conn.execute('INSERT INTO ra_runs_done (run_id, done_at) VALUES (?,?)', (run_id, r['created_at']))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# ══════════════════════════════════════════════════════════════════════════
#  Counting
# ══════════════════════════════════════════════════════════════════════════
def count(conn, co, column, value):
    """Results of one search string ('string_id'), one analysis ('group_id') or
    one pasted page ('run_id', with a list of batch ids). Each person counts once,
    with the verdict of their latest card."""
    assert column in ('string_id', 'group_id', 'run_id')
    vals = list(value) if isinstance(value, (list, tuple)) else [value]
    out = dict(cards=0, people=0, open=0, maybe=0, skip=0, unknown=0, new=0, repeat=0, possible=0, seen_on_another_job=0)
    if not vals:
        return out
    # SQLite: with MAX() in the select, the bare columns come from that same row
    q = ('SELECT g.*, p.first_run, p.maybe_same_as, CASE WHEN p.first_run<g.first_here THEN NOT EXISTS(SELECT 1 FROM ra_sightings x '
         'WHERE x.person_id=g.person_id AND x.mandate_id=g.mandate_id AND x.run_id<g.first_here) ELSE 0 END AS other_job FROM ('
         'SELECT person_id, COUNT(*) AS n, MAX(run_id) AS last_here, verdict, mandate_id, '
         '(SELECT MIN(run_id) FROM ra_sightings s2 WHERE s2.person_id=s.person_id AND s2.company_id=s.company_id AND s2.{c} IN ({q})) '
         'AS first_here FROM ra_sightings s WHERE company_id=? AND {c} IN ({q}) GROUP BY person_id) g '
         'JOIN ra_people p ON p.id=g.person_id').format(c=column, q=','.join('?' * len(vals)))
    for r in conn.execute(q, vals + [co] + vals):
        out['cards'] += r['n']
        out['people'] += 1
        out[r['verdict'] if r['verdict'] in ('open', 'maybe', 'skip') else 'unknown'] += 1
        kind = 'repeat' if r['first_run'] < r['first_here'] else ('possible' if r['maybe_same_as'] else 'new')
        out[kind] += 1
        out['seen_on_another_job'] += 1 if r['other_job'] else 0
    return out


# ══════════════════════════════════════════════════════════════════════════
#  Loading the old screenings
# ══════════════════════════════════════════════════════════════════════════
def pending(conn, limit=LOAD_BATCH, co=0):
    """Batches whose people are not saved yet, oldest first."""
    return [r[0] for r in conn.execute(
        'SELECT r.id FROM ext_screen_runs r INDEXED BY idx_ext_screen_runs_list WHERE NOT EXISTS (SELECT 1 FROM ra_runs_done d WHERE d.run_id=r.id)'
        + (' AND r.company_id=?' if co else '') + ' ORDER BY r.id LIMIT ?', ([co] if co else []) + [limit])]


def load_some(limit=LOAD_BATCH):
    """Returns how many batches were handled."""
    conn = get_db()
    try:
        ids = pending(conn, limit)
        for rid in ids:
            try:
                save_people(conn, rid)
            except Exception as e:
                if 'locked' in str(e).lower() or 'full' in str(e).lower():
                    raise                              # not this batch's fault: try again later
                print('[ra-people] batch %s skipped: %s: %s' % (rid, type(e).__name__, e))
                conn.execute('INSERT OR IGNORE INTO ra_runs_done (run_id, done_at) VALUES (?,?)', (rid, 'failed'))
                conn.commit()
        return len(ids)
    finally:
        conn.close()


def _loop():
    time.sleep(45)                                     # let the app start first
    while True:
        try:
            n = load_some()
            if not n:                                  # then their function and product tags
                from modules.sa_map import load_some as tag_some
                n = tag_some()
        except Exception as e:
            print('[ra-people] loading paused: %s' % e)
            n = 0
        time.sleep(1.5 if n else 600)


def start_worker():
    global _started
    if _started or 'pytest' in sys.modules or os.environ.get('HIRELAB_NO_WORKERS'):
        return
    _started = True
    threading.Thread(target=_loop, daemon=True, name='ra-people').start()
