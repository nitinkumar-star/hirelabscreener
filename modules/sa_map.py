"""
Naukri Talent Map (Screening Agent, Wave 2A)

Every person seen on a screened Naukri page (ra_people) gets two tags: function
and product. Later "business development + LV, Pune" finds them again.

Function  read from the CURRENT title by code (match_text.function_of_title). When
          the AI also tags (switch below) both are compared: a difference is marked
          "check tag" and the title wins. A title that says nothing ("Deputy Manager")
          takes the AI's answer, else a guess from the key skills (always marked "check
          tag"), else it stays "not clear".
Product   the skill dictionary on title and key skills; else the AI's answer; else
          the dictionary on the whole card; else "not shown".
Admin     a correction wins and no later screening changes it. The old tag, who and
          when are kept in sa_tag_log.

In the map: people whose function is the function of a job they were screened for,
or near it (NEARBY of match_text unless the admin changed the list for this map,
modules/sa_map_admin.py), for every product. All others stay only in the
search history. sa_tags.job_functions collects the functions of those jobs, so a
person enters when a matching job sees them later.

AI tags come in the same AI answer as the verdict, after the scores, never in an
extra call. They are OFF until the admin has run the comparison on made-up cards.
Tagging saved cards uses code only and never calls the AI. A failure here never
stops a screening.

Routes (company admins only)
  GET  /api/sa/map                          the map (?show= &function= &product= &company= &city= &exp_min= &exp_max= &seen_since= &q= &offset= &brief=1)
  POST /api/sa/map/<person>/tag             {"function", "products": [..]}   the admin's correction or confirmation
  POST /api/sa/map/<person>/suggest         {"function", "products", "reason"}   from Claude, waits for the admin
  POST /api/sa/map/suggestions/<id>/<yes|no>
  GET  /api/sa/map/<person>/history         old tags
  GET  /api/sa/map/ai · POST {"on"} · POST /api/sa/map/ai/compare
  GET  /sa-map-ui.js                        the screen
"""

import json
import os
import re
import time

from flask import Blueprint, Response, request

from modules import match_text as mt
from modules import ra_people, register_migration
from modules.ra_search import Bad, _admin, _body, _int, _lock, _via
from modules.shared import effective_company_id, real_user_id, ts

bp = Blueprint('sa_map', __name__, url_prefix='/api/sa/map')
pages = Blueprint('sa_map_ui', __name__)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

TAG_REV = 3                       # raise it when the reading below improves: saved cards are tagged again
LOAD_BATCH = 5
PAGE, PAGE_BRIEF, TOP = 40, 25, 30
MAX_PRODUCTS = 4
PRODUCTS = {
    'lv': 'LV switchgear and panels', 'mv': 'MV switchgear', 'hv': 'HV / GIS', 'power': 'Transformers and DG sets', 'cables': 'Cables and wires',
    'lighting': 'Lighting and wiring devices', 'bms': 'BMS and building tech', 'automation': 'Industrial automation', 'solar': 'Solar and storage',
    'ups': 'UPS and batteries', 'datacenter': 'Data center', 'ev': 'EV charging',
}
# short words of titles and cards that the skill dictionary leaves out
_ALSO = {
    'lv': r'\b(lv|low voltage)\b', 'mv': r'\b(mv|medium voltage)\b', 'hv': r'\b(ehv|high voltage)\b', 'power': r'\btransformers?\b', 'cables': r'\bcables?\b',
    'automation': r'\b(industrial|factory|process) automation\b', 'solar': r'\bsolar\b|\bphotovoltaic', 'datacenter': r'\bdata cent(er|re)s?\b', 'ev': r'\bev charg',
}
_ALSO = [(k, re.compile(rx, re.I)) for k, rx in _ALSO.items()]
_words = None


@register_migration
def migrate(conn):
    for sql in (
        '''CREATE TABLE IF NOT EXISTS sa_tags (
            person_id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL,
            function TEXT DEFAULT '', function_from TEXT DEFAULT '',      -- title | ai | skills | ai_check | admin
            products TEXT DEFAULT ',', product_from TEXT DEFAULT '',      -- card | ai | admin
            title TEXT DEFAULT '', title_function TEXT DEFAULT '', card_products TEXT DEFAULT ',',
            ai_function TEXT DEFAULT '', ai_products TEXT DEFAULT ',',
            needs_check INTEGER DEFAULT 0, no_current_job INTEGER DEFAULT 0,
            job_functions TEXT DEFAULT ',', in_map INTEGER DEFAULT 0,
            company_key TEXT DEFAULT '', city TEXT DEFAULT '', cities TEXT DEFAULT ',', labels TEXT DEFAULT '',
            from_run INTEGER DEFAULT 0, updated_at TEXT DEFAULT ''
        )''',
        'CREATE INDEX IF NOT EXISTS idx_sa_tags_map ON sa_tags(company_id, in_map, function)',
        '''CREATE TABLE IF NOT EXISTS sa_tag_runs (
            run_id INTEGER PRIMARY KEY, company_id INTEGER DEFAULT 0, mandate_id INTEGER DEFAULT 0, job_function TEXT DEFAULT '', rev INTEGER DEFAULT 0
        )''',
        '''CREATE TABLE IF NOT EXISTS sa_tag_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, person_id INTEGER NOT NULL,
            status TEXT NOT NULL,                                         -- done | suggested | rejected
            old_function TEXT DEFAULT '', old_products TEXT DEFAULT ',', new_function TEXT DEFAULT '', new_products TEXT DEFAULT ',',
            reason TEXT DEFAULT '', created_by INTEGER DEFAULT 0, via TEXT DEFAULT '', created_at TEXT DEFAULT '',
            decided_by INTEGER DEFAULT 0, decided_at TEXT DEFAULT ''
        )''',
        'CREATE INDEX IF NOT EXISTS idx_sa_tag_log ON sa_tag_log(company_id, status, person_id)',
        # people the admin deleted: only the number of the emptied record
        "CREATE TABLE IF NOT EXISTS sa_deleted (person_id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, deleted_by INTEGER DEFAULT 0, deleted_at TEXT DEFAULT '')",
        # people already sent to the AI by "AI for unclear functions": nobody is paid for twice
        "CREATE TABLE IF NOT EXISTS sa_ai_asked (person_id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, status TEXT DEFAULT 'asking', at TEXT DEFAULT '')",
        "CREATE TABLE IF NOT EXISTS sa_settings (company_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT DEFAULT '', updated_by INTEGER DEFAULT 0, updated_at TEXT DEFAULT '', PRIMARY KEY (company_id, key))",
    ):
        conn.execute(sql)
    conn.commit()


def _get(conn, co, key):
    r = conn.execute('SELECT value FROM sa_settings WHERE company_id=? AND key=?', (co, key)).fetchone()
    return r['value'] if r else ''


def _set(conn, co, key, value):
    conn.execute('INSERT OR REPLACE INTO sa_settings (company_id, key, value, updated_by, updated_at) VALUES (?,?,?,?,?)', (co, key, value, int(real_user_id() or 0), ts()))


# ══════════════════════════════════════════════════════════════════════════
#  Reading the tags
# ══════════════════════════════════════════════════════════════════════════
def _pack(keys):
    return ',' + ''.join(k + ',' for k in keys)


def _unpack(v):
    return [k for k in str(v or '').split(',') if k]


def products_in(text):
    """Product groups named in a text, the most often named first."""
    global _words
    from modules.match_rank import Haystack, _base, tokens
    if _words is None:
        _words = [(v['domain'], {' '.join(tokens(a)) for a in v['aliases']}) for v in _base().values() if v['category'] == 'product' and v['domain'] in PRODUCTS]
    hay, n = Haystack(text), {}
    for k, aliases in _words:
        if any(hay.has_norm(a) for a in aliases):
            n[k] = n.get(k, 0) + 1
    for k, rx in _ALSO:
        if k not in n and rx.search(str(text or '')):
            n[k] = 1
    order = list(PRODUCTS)
    return sorted(n, key=lambda k: (-n[k], order.index(k)))[:MAX_PRODUCTS]


# Titles that match_text does not know. They stay here: match_text also decides who is shown on Matching Candidates.
_MORE_TITLES = [(k, re.compile(rx, re.I)) for k, rx in (
    ('presales', r'\bbids\b|\bbidding\b|\bapplications? (expert|lead|head)\b'), ('product', r'\b(offer|category) (manager|management|head|lead)\b'),
    ('quality', r'\btest(ing)? (&|and|engineer|lead|manager)|\breliability\b'),
)]
_WORDS = ('sales', 'marketing', 'production', 'product manager', 'procurement', 'purchase', 'quality', 'maintenance', 'service', 'projects', 'design', 'tendering', 'estimation', 'development')
# skills that people of every function write
_ANY_JOB = re.compile(r'^(project (management|planning|coordination)|data (entry|analysis|analytics|visualization)|accounting|recruitment|training|team .*|service|design|software|quality)$', re.I)


def title_function(title):
    """The function a title states; also when Naukri cut its last word ("Strategic Mark...")."""
    t = ' '.join(str(title or '').split())
    f = mt.function_of_title(t) or next((k for k, rx in _MORE_TITLES if rx.search(t)), '')
    cut = re.match(r'^(.*?)([A-Za-z]{3,})\s?(?:\.{2,}|\u2026)$', t)
    if f or not cut:
        return f
    got = {mt.function_of_title(cut.group(1) + w) for w in _WORDS if w.startswith(cut.group(2).lower())}
    return got.pop() if len(got) == 1 else ''


def skills_function(skills):
    """A guess: the function that at least two key skills name, and more than any other function. Else ''."""
    n = {}
    for s in str(skills or '').split(','):
        f = '' if _ANY_JOB.match(s.strip()) else mt.function_of_title(s)
        if f:
            n[f] = n.get(f, 0) + 1
    top = sorted(n.values(), reverse=True)
    return max(n, key=n.get) if top and top[0] >= 2 and (len(top) == 1 or top[0] > top[1]) else ''


def clean_ai(v):
    """{'function', 'products'} of the AI's answer; a wrong or missing value is empty."""
    v = v if isinstance(v, dict) else {}
    p = v.get('products')
    p = p if isinstance(p, list) else [p]
    f = str(v.get('function') or '').strip().lower()
    return {'function': f if f in mt.FUNCTIONS else '', 'products': [k for k in dict.fromkeys(str(x or '').strip().lower() for x in p) if k in PRODUCTS][:MAX_PRODUCTS]}


def nearby(conn, co):
    """{job function: [functions near it]} for this map: the admin's list, else the one of match_text."""
    try:
        own = json.loads(_get(conn, co, 'nearby') or '{}')
    except ValueError:
        own = {}
    return {j: [f for f in own.get(j, mt.NEARBY.get(j, ())) if f in mt.FUNCTIONS and f != j] for j in mt.FUNCTIONS}


def _in_map(function, job_functions, near):
    return int(bool(function) and any(function == j or function in near.get(j, ()) for j in job_functions))


def _deleted(conn, ids):
    """Those of these people whom the admin deleted (modules/sa_map_admin.py): never tagged again."""
    return {r[0] for r in conn.execute('SELECT person_id FROM sa_deleted WHERE person_id IN (%s)' % ','.join('?' * len(ids)), ids)} if ids else set()


def _labels(function, products):
    return ' '.join([mt.FUNCTIONS.get(function, '')] + ['%s %s' % (k, PRODUCTS[k]) for k in products]).lower()


def _now_text(card, previous):
    """The card without the earlier job: an old employer's name says nothing about today's product."""
    t = re.sub(r'(?im)^\s*previous\b[ :]*(\n)?[^\n]*', ' ', str(card or ''))
    return t.replace(previous, ' ') if len(previous or '') > 3 else t


def _row(old, p, card, run_id, job_fn, near):
    """The new sa_tags values of one person after one card. p: ra_people row. old: sa_tags row or None."""
    from modules.card_facts import previous_only
    from modules.talent_map import company_key
    old = dict(old) if old else {}
    jobs = _unpack(old.get('job_functions'))
    if job_fn and job_fn not in jobs:
        jobs.append(job_fn)
    if old and run_id < old['from_run']:                # an older page: only its job counts
        return dict(old, job_functions=_pack(jobs), in_map=_in_map(old['function'], jobs, near))
    ai = clean_ai(card.get('tags'))
    same_title = old.get('title') == p['title']
    ai_f = ai['function'] or (old.get('ai_function') or '' if same_title else '')
    ai_p = ai['products'] or (_unpack(old.get('ai_products')) if same_title else [])
    t_f = title_function(p['title'])
    s_f = '' if t_f or ai_f else skills_function(p['key_skills'])
    c_p = products_in('%s ; %s' % (p['title'], p['key_skills']))
    clash = bool(t_f and ai_f and t_f != ai_f)
    if old.get('function_from') == 'admin':
        fn, f_from, clash = old['function'], 'admin', False
    else:
        fn, f_from = t_f or ai_f or s_f, 'title' if t_f else 'ai' if ai_f else 'skills' if s_f else ''
        if f_from == 'ai' and not ai['function'] and old.get('function_from') == 'ai_check':
            f_from = 'ai_check'                          # asked later, from title and skills only
        clash = clash or f_from in ('skills', 'ai_check')    # a guess is always for the admin to check
    if old.get('product_from') == 'admin':
        pr, p_from = _unpack(old['products']), 'admin'
    else:
        pr = c_p or ai_p or products_in(_now_text(card.get('card'), p['previous_company']))
        p_from = 'ai' if ai_p and not c_p else 'card' if pr else ''
        clash = clash or bool(c_p and ai_p and not set(c_p) & set(ai_p))
    cities = [x for x in dict.fromkeys(mt.city(c) for c in mt.split_places(p['location'])) if x and x != 'india'][:8]
    return {'function': fn, 'function_from': f_from, 'products': _pack(pr), 'product_from': p_from, 'title': p['title'], 'title_function': t_f, 'card_products': _pack(c_p),
            'ai_function': ai_f, 'ai_products': _pack(ai_p), 'needs_check': int(clash), 'no_current_job': int(previous_only(card.get('card') or '')),
            'job_functions': _pack(jobs), 'in_map': _in_map(fn, jobs, near), 'company_key': company_key(p['company']), 'city': cities[0] if cities else '', 'cities': _pack(cities),
            'labels': _labels(fn, pr), 'from_run': run_id}


def _job_function(conn, co, mid):
    m = conn.execute('SELECT role FROM mandates WHERE id=? AND owner_id=?', (mid, co)).fetchone()
    r = conn.execute('SELECT profile FROM mandate_job_profile WHERE company_id=? AND mandate_id=?', (co, mid)).fetchone()
    try:
        titles = (json.loads(r['profile'] or '{}') or {}).get('titles') if r else []
    except ValueError:
        titles = []
    return mt.function_of_job(m['role'] if m else '', titles if isinstance(titles, list) else [])


def tag_run(conn, run_id, cards=None):
    """Tag the people of one saved screening batch. Code only. One short transaction.
    Without cards (a saved batch) the city and key skills are also read again from the
    card: earlier versions kept only the first skill and sometimes a page label as city."""
    r = conn.execute('SELECT company_id, mandate_id, cards FROM ext_screen_runs WHERE id=?', (run_id,)).fetchone()
    if not r:
        return
    again = cards is None
    cards, co = json.loads(r['cards'] or '[]') if again else cards, r['company_id']
    job_fn = _job_function(conn, co, r['mandate_id'])
    people = conn.execute('SELECT s.card_no, p.id, p.title, p.company, p.previous_company, p.location, p.key_skills, p.last_run FROM ra_sightings s JOIN ra_people p ON p.id=s.person_id '
                          'WHERE s.run_id=? ORDER BY s.card_no', (run_id,)).fetchall()
    better = {}
    if again:
        for i, p in enumerate(people):
            if p['last_run'] == run_id and p['card_no'] < len(cards):        # the card that describes the person
                x = ra_people.person_of(cards[p['card_no']])
                better[p['id']] = (x['location'], x['key_skills'] or p['key_skills'], p['id'])
        people = [dict(p, location=better[p['id']][0], key_skills=better[p['id']][1]) if p['id'] in better else p for p in people]
    _lock(conn)
    try:
        gone, near = _deleted(conn, [p['id'] for p in people]), nearby(conn, co)      # inside the lock: a person may just have been deleted
        conn.executemany('UPDATE ra_people SET location=?, key_skills=? WHERE id=?', [v for k, v in better.items() if k not in gone])
        for p in (p for p in people if p['id'] not in gone):
            old = conn.execute('SELECT * FROM sa_tags WHERE person_id=?', (p['id'],)).fetchone()
            v = dict(_row(old, p, cards[p['card_no']] if p['card_no'] < len(cards) else {}, run_id, job_fn, near), person_id=p['id'], company_id=co, updated_at=ts())
            conn.execute('INSERT OR REPLACE INTO sa_tags (%s) VALUES (%s)' % (', '.join(v), ','.join('?' * len(v))), list(v.values()))
        conn.execute('INSERT OR REPLACE INTO sa_tag_runs (run_id, company_id, mandate_id, job_function, rev) VALUES (?,?,?,?,?)', (run_id, co, r['mandate_id'], job_fn, TAG_REV))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def pending(conn, limit=LOAD_BATCH):
    return [r[0] for r in conn.execute("SELECT d.run_id FROM ra_runs_done d WHERE d.done_at<>'failed' AND NOT EXISTS (SELECT 1 FROM sa_tag_runs t WHERE t.run_id=d.run_id AND t.rev=?) "
                                       'ORDER BY d.run_id LIMIT ?', (TAG_REV, limit))]


def load_some(limit=LOAD_BATCH):
    """Tag saved screenings that have no tags yet. Called by the loop of ra_people. Returns how many were handled."""
    from modules.shared import get_db
    conn = get_db()
    try:
        ids = pending(conn, limit)
        for rid in ids:
            try:
                tag_run(conn, rid)
            except Exception as e:
                if 'locked' in str(e).lower() or 'full' in str(e).lower():
                    raise
                print('[sa-map] batch %s not tagged: %s: %s' % (rid, type(e).__name__, e))
                conn.execute('INSERT OR REPLACE INTO sa_tag_runs (run_id, rev) VALUES (?,?)', (rid, TAG_REV))
                conn.commit()
        return len(ids)
    finally:
        conn.close()


def after_save(conn, run_id, cards):
    """Called after a screening saved its people. Never raises: the loop tags the batch later."""
    try:
        tag_run(conn, run_id, cards)
    except Exception as e:
        print('[sa-map] batch %s not tagged yet: %s: %s' % (run_id, type(e).__name__, e))


# ══════════════════════════════════════════════════════════════════════════
#  AI tags in the screening answer
# ══════════════════════════════════════════════════════════════════════════
AI_MARK = 'TAGS FOR THE TALENT MAP'
AI_PROMPT = '\n\n' + AI_MARK + ''': first answer every field above exactly as described. Then add two more fields at the END of each entry, after "flags".
They are labels for a later search. They must not change role_fit, domain_fit, core_fit, rule_break or the reason.
"tag_function": what the person does in the CURRENT role, never from an older job or a stray keyword. One of: ''' + ', '.join('%s (%s)' % x for x in mt.FUNCTIONS.items()) + '''; "" when the card does not show it.
"tag_products": up to 2 product lines the person works with, as a list. Only from: ''' + ', '.join('%s (%s)' % x for x in PRODUCTS.items()) + '''; [] when the card does not show one.'''
AI_EXTRA_TOKENS = 30              # per card


def ai_on():
    """Does the screening AI also tag, for this company? Never raises."""
    from modules.shared import get_db
    try:
        conn = get_db()
        try:
            return _get(conn, effective_company_id(), 'ai_tags') == '1'
        finally:
            conn.close()
    except Exception as e:
        print('[sa-map] AI tags off: %s' % e)
        return False


def from_answer(item):
    """The tags in one entry of the AI's answer, None when there are none."""
    t = clean_ai({'function': item.get('tag_function'), 'products': item.get('tag_products')})
    return t if t['function'] or t['products'] else None


# 20 made-up cards for one made-up job: (title, company, skills, years, LPA, city, right function, right product)
_DEMO = (
    ('Area Sales Manager', 'Demo Switchgear', 'ACB, MCCB, panel builders', 8, 11, 'Pune', 'sales', 'lv'),
    ('Sales Engineer', 'Panel Works', 'LV panels, MCC, contractors', 5, 7, 'Mumbai', 'sales', 'lv'),
    ('Key Account Manager', 'Northern Electric', 'low voltage switchgear, OEM', 9, 14, 'Pune', 'sales', 'lv'),
    ('Business Development Manager', 'Breaker House', 'MCCB, MCB, consultants', 10, 15, 'Pune', 'bd', 'lv'),
    ('Marketing Manager', 'Demo Switchgear', 'MCB, distribution boards, campaigns', 9, 13, 'Mumbai', 'marketing', 'lv'),
    ('Production Manager', 'Demo Switchgear', 'MCCB assembly, line balancing', 12, 14, 'Nashik', 'production', 'lv'),
    ('Quality Engineer', 'Panel Works', 'LV panels, inspection, testing', 6, 7, 'Pune', 'quality', 'lv'),
    ('Sales Manager', 'Cable House', 'LT cables, armoured cable, dealers', 9, 12, 'Pune', 'sales', 'cables'),
    ('Regional Sales Manager', 'Sun Demo Energy', 'solar inverters, solar modules', 11, 16, 'Delhi', 'sales', 'solar'),
    ('Tendering Engineer', 'Northern Electric', 'LV switchgear, estimation', 5, 6, 'Pune', 'presales', 'lv'),
    ('Service Engineer', 'Breaker House', 'ACB retrofit, field service', 7, 8, 'Mumbai', 'service', 'lv'),
    ('Purchase Manager', 'Panel Works', 'procurement of MCCB and busbar', 10, 11, 'Pune', 'procurement', 'lv'),
    ('Deputy Manager', 'Demo Switchgear', 'ACB, MCCB, sales targets, dealers', 9, 12, 'Pune', 'sales', 'lv'),
    ('Senior Engineer', 'Grid Demo', 'VCB, RMU, selling to utilities', 8, 10, 'Nagpur', 'sales', 'mv'),
    ('Product Manager', 'Northern Electric', 'MCB, pricing, launches', 10, 18, 'Mumbai', 'product', 'lv'),
    ('Sales Executive', 'Light Demo', 'LED lighting, retail', 4, 5, 'Pune', 'sales', 'lighting'),
    ('Site Engineer', 'Build Demo', 'electrical installation, contractors', 6, 6, 'Pune', 'projects', ''),
    ('Channel Sales Manager', 'Demo Switchgear', 'MCB, distributors, retail', 12, 17, 'Pune', 'sales', 'lv'),
    ('Automation Sales Engineer', 'Control Demo', 'PLC, VFD, SCADA', 6, 8, 'Pune', 'sales', 'automation'),
    ('HR Manager', 'Demo Switchgear', 'recruitment, payroll', 10, 12, 'Pune', 'hr', ''),
)


def _compare():
    """The same 20 made-up cards three times: the usual way, the usual way again, with tags."""
    from modules import card_facts as cf
    from modules import naukri_screen as ns
    from modules.shared import _core
    core = _core()
    key = ns._deepseek_key(core)
    if not key:
        raise Bad('No AI key is set in ATS Settings.')
    cards = [{'key': str(i), 'text': 'Person %d\n%dy 0m  ₹ %d Lacs  %s\nCurrent: %s at %s\nKey skills: %s' % (i + 1, d[3], d[4], d[5], d[0], d[1], d[2])} for i, d in enumerate(_DEMO)]
    limits = {'exp_min': 5, 'exp_max': 12, 'ctc_max': 15, 'locations': ['Pune', 'Mumbai']}
    firms = mt.resolve_companies({'target': ['Demo Switchgear', 'Breaker House']}, 'Client Demo')
    facts = {c['key']: cf.card_facts(c['text'], limits, firms) for c in cards}
    system = ns.SCREEN_PROMPT_V2.format(
        budget='BUDGET: up to 15 LPA.', rules='(none yet)', past='', job='LV Sales Manager for Client Demo, Pune. Sells LV switchgear (ACB, MCCB, MCB) to panel builders, contractors and dealers.',
        breakdown='Core: LV switchgear sales; panel builders and dealers. Experience 5 to 12 years. Not this: production, quality, purchase.')
    chunks, start, out = [cards[i:i + ns.SCREEN_CHUNK] for i in range(0, len(cards), ns.SCREEN_CHUNK)], time.time(), []
    for s in (system, system, system + AI_PROMPT):
        if time.time() - start > 60:
            raise Bad('The AI is slow at the moment. Try again later. Nothing was changed.', 503)
        got = {}
        for chunk, (raw, exc) in zip(chunks, ns._screen_chunks(core, key, s, chunks, facts)):
            if exc is not None:
                raise Bad(ns.ai_error_info(exc)[0], 502)
            for k, item in ns.rubric_items(raw, [c['key'] for c in chunk]).items():
                got[k] = dict(cf.combine(item, facts[k], limits), tags=from_answer(item) or {'function': '', 'products': []})
        out.append(got)
    a, b, t = out
    rows = []
    for i, d in enumerate(_DEMO):
        k = str(i)
        if not (k in a and k in b and k in t):
            raise Bad('The AI did not answer for every card. Try again. Nothing was changed.', 502)
        f, p = t[k]['tags']['function'], t[k]['tags']['products']
        rows.append({'title': d[0], 'company': d[1], 'now': [a[k]['verdict'], a[k]['score']], 'again': [b[k]['verdict'], b[k]['score']], 'with_tags': [t[k]['verdict'], t[k]['score']],
                     'function': mt.FUNCTIONS.get(f, 'not shown'), 'function_right': f == d[6], 'products': [PRODUCTS[x] for x in p], 'product_right': (d[7] in p) if d[7] else not p})
    diff = lambda x: {'verdicts': sum(1 for r in rows if r['now'][0] != r[x][0]), 'biggest_score_change': max(abs((r['now'][1] or 0) - (r[x][1] or 0)) for r in rows)}
    return {'at': ts(), 'cards': len(rows), 'same_way_again': diff('again'), 'with_tags': diff('with_tags'), 'functions_right': sum(r['function_right'] for r in rows),
            'products_right': sum(r['product_right'] for r in rows), 'rows': rows}


def _ai_state(conn, co):
    try:
        last = json.loads(_get(conn, co, 'ai_tags_compare') or 'null')
    except ValueError:
        last = None
    return {'on': _get(conn, co, 'ai_tags') == '1', 'last_comparison': last}


@bp.route('/ai', methods=['GET'])
@_admin
def ai_state(conn, co):
    """Are AI tags on, and the last comparison on made-up cards."""
    return _ai_state(conn, co)


@bp.route('/ai', methods=['POST'])
@_admin
def ai_switch(conn, co):
    d = _body()
    if _via(d) == 'claude':
        raise Bad('Only the admin can switch this, on the ATS screen.', 403)
    if d.get('on') is True and not _ai_state(conn, co)['last_comparison']:
        raise Bad('Run the comparison first, so you can see what changes.')
    _set(conn, co, 'ai_tags', '1' if d.get('on') is True else '0')
    conn.commit()
    return _ai_state(conn, co)


@bp.route('/ai/compare', methods=['POST'])
@_admin
def ai_compare(conn, co):
    from modules import naukri_screen as ns
    if _via(_body()) == 'claude':
        raise Bad('Only the admin can run this, on the ATS screen.', 403)
    if not ns._rate_ok('tag-compare', int(real_user_id() or 0), 3):
        raise Bad('This ran 3 times in the last minutes. Wait a little and retry.', 429)
    conn.commit()
    got = _compare()
    _set(conn, co, 'ai_tags_compare', json.dumps(got, ensure_ascii=False))
    conn.commit()
    return _ai_state(conn, co)


# ══════════════════════════════════════════════════════════════════════════
#  The map
# ══════════════════════════════════════════════════════════════════════════
SHOW = {'map': 't.in_map=1', 'check': "t.needs_check=1", 'unclear': "t.function=''"}
_SKIP = {'and', 'or', 'in', 'the', 'with', 'for', 'of', 'at'}


def _like(v):
    return '%' + v.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'


def _pick(value, names, what):
    """A key or its name -> key."""
    v = ' '.join(str(value or '').split()).lower()
    if not v:
        return ''
    k = next((k for k, n in names.items() if v in (k, n.lower())), '')
    if not k:
        raise Bad('Unknown %s "%s". Use one of: %s.' % (what, v[:40], ', '.join(names)))
    return k


def _where(co, a):
    from modules.talent_map import company_key
    show = a.get('show') or 'map'
    if show not in SHOW:
        raise Bad('show must be map, check or unclear.')
    w, v = ['t.company_id=?', SHOW[show]], [co]

    def add(sql, *x):
        w.append(sql)
        v.extend(x)
    f, p = _pick(a.get('function'), mt.FUNCTIONS, 'function'), _pick(a.get('product'), dict(PRODUCTS, none='not shown'), 'product')
    if f:
        add('t.function=?', f)
    if p:
        add('t.products LIKE ?', '%,' + p + ',%') if p != 'none' else add("t.products=','")
    if company_key(a.get('company')):
        add("t.company_key LIKE ? ESCAPE '\\'", _like(company_key(a.get('company'))))
    if mt.city(a.get('city') or ''):
        add("t.cities LIKE ? ESCAPE '\\'", _like(mt.city(a.get('city'))))
    for k, op in (('exp_min', '>='), ('exp_max', '<=')):
        if str(a.get(k) or '').strip():
            try:
                add('p.experience%s?' % op, float(a.get(k)))
            except ValueError:
                raise Bad('Experience must be a number.')
    if str(a.get('seen_since') or '').strip():
        if not re.match(r'^\d{4}-\d\d-\d\d$', a.get('seen_since')):
            raise Bad('The date must look like 2026-12-31.')
        add('p.last_seen>=?', a.get('seen_since'))
    for x in re.findall(r'[^\W_]+', str(a.get('q') or '').lower())[:8]:
        if x in _SKIP:
            continue
        if len(x) <= 3:                                  # "lv" is not inside "silva"
            add("' '||replace(replace(replace(replace(lower(p.name||' '||p.title||' '||p.company||' '||p.key_skills||' '||t.labels),',',' '),'/',' '),'-',' '),'(',' ')||' ' LIKE ?", '% ' + x + ' %')
        else:
            add("(lower(p.name||' '||p.title||' '||p.company||' '||p.previous_company||' '||p.location||' '||p.key_skills||' '||t.labels) LIKE ? OR t.cities LIKE ?)", _like(x), _like(mt.city(x)))
    return ' FROM sa_tags t JOIN ra_people p ON p.id=t.person_id WHERE ' + ' AND '.join(w), v


def _ins(ids):
    return ','.join('?' * len(ids))


def _searches(conn, co, ids):
    """{person: ["LVS-007, LV Sales Manager (Client)"]}, newest first."""
    out = {}
    for r in conn.execute('SELECT s.person_id, s.string_id, s.mandate_id, MAX(s.run_id) AS last, x.number, m.role, m.client FROM ra_sightings s LEFT JOIN ra_strings x ON x.id=s.string_id '
                          'LEFT JOIN mandates m ON m.id=s.mandate_id WHERE s.company_id=? AND s.person_id IN (%s) GROUP BY s.person_id, s.string_id, s.mandate_id ORDER BY last DESC' % _ins(ids), [co] + ids):
        out.setdefault(r['person_id'], []).append('%s, %s' % (r['number'] or 'String not recorded', '%s (%s)' % (r['role'], r['client'] or '-') if r['role'] else 'job deleted'))
    return out


def _ats(conn, co, rows):
    """{person: {'candidate_id', 'job', 'client', 'stage'}} of people who are in the ATS: linked CV, else the same name and company."""
    from modules.sa_check import _in_ats
    out = _in_ats(conn, co, 0, [{'n': r['id'], 'name': r['name'], 'card': 'Current: %s at %s\nPrevious: %s\n%s' % (r['title'], r['company'], r['previous_company'], r['location'])} for r in rows])
    for r in conn.execute("SELECT l.person_id, c.id, c.stage, m.role, m.client FROM sa_links l JOIN candidates c ON c.id=l.candidate_id AND c.owner_id=l.company_id LEFT JOIN mandates m ON m.id=c.mandate_id "
                          "WHERE l.company_id=? AND l.status='linked' AND l.person_id IN (%s)" % _ins(rows), [co] + [r['id'] for r in rows]):
        out.setdefault(r['person_id'], {'candidate_id': r['id'], 'job': r['role'] or '', 'client': r['client'] or '', 'stage': r['stage'] or ''})
    return out


def tag_out(t):
    """One person's tags for the screen and for Claude."""
    if not t:
        return None
    ai = {'function': mt.FUNCTIONS.get(t['ai_function'], ''), 'products': [PRODUCTS[k] for k in _unpack(t['ai_products']) if k in PRODUCTS]}
    return {'function': t['function'], 'function_name': mt.FUNCTIONS.get(t['function'], 'not clear'), 'function_from': t['function_from'], 'products': _unpack(t['products']),
            'product_names': [PRODUCTS[k] for k in _unpack(t['products']) if k in PRODUCTS] or ['not shown'], 'product_from': t['product_from'], 'check_tag': bool(t['needs_check']),
            'ai_says': ai if t['needs_check'] and t['function_from'] != 'ai_check' and (ai['function'] or ai['products']) else None, 'guess': t['function_from'] in ('skills', 'ai_check'), 'in_map': bool(t['in_map'])}


def tags_of(conn, co, ids):
    """{person id: tags} for other screens. Never raises."""
    try:
        return {r['person_id']: tag_out(r) for r in conn.execute('SELECT * FROM sa_tags WHERE company_id=? AND person_id IN (%s)' % _ins(ids), [co] + list(ids))} if ids else {}
    except Exception as e:
        print('[sa-map] tags not read: %s' % e)
        return {}


def _waiting(conn, co):
    return [{'id': r['id'], 'person_id': r['person_id'], 'name': r['name'], 'title': r['title'], 'company': r['company'], 'reason': r['reason'], 'at': r['created_at'],
             'now': [mt.FUNCTIONS.get(r['function'], 'not clear')] + ([PRODUCTS[k] for k in _unpack(r['products'])] or ['not shown']),
             'new': [mt.FUNCTIONS.get(r['new_function'], 'not clear')] + ([PRODUCTS[k] for k in _unpack(r['new_products'])] or ['not shown'])}
            for r in conn.execute("SELECT l.*, t.function, t.products, p.name, p.title, p.company FROM sa_tag_log l JOIN sa_tags t ON t.person_id=l.person_id JOIN ra_people p ON p.id=l.person_id "
                                  "WHERE l.company_id=? AND l.status='suggested' ORDER BY l.id LIMIT 50", (co,))]


@bp.route('', methods=['GET'])
@_admin
def read_map(conn, co):
    """Naukri Talent Map: people seen in screenings by function and product (?function= &product= &company= &city= &exp_min= &exp_max= &seen_since= &q= &offset=)."""
    a, brief = request.args, request.args.get('brief') in ('1', 'true')
    offset, size = max(0, _int(a.get('offset'))), PAGE_BRIEF if brief else PAGE
    sql, v = _where(co, a)
    total = conn.execute('SELECT COUNT(*)' + sql, v).fetchone()[0]
    rows = conn.execute('SELECT p.*, t.person_id' + sql + ' ORDER BY p.last_seen DESC, p.id DESC LIMIT ? OFFSET ?', v + [size, offset]).fetchall()
    ids = [r['id'] for r in rows]
    tags = {r['person_id']: r for r in conn.execute('SELECT * FROM sa_tags WHERE person_id IN (%s)' % _ins(ids), ids)} if ids else {}
    where, ats = (_searches(conn, co, ids), _ats(conn, co, rows)) if ids else ({}, {})
    people = []
    for r in rows:
        s, t = where.get(r['id'], []), tags[r['id']]
        x = {'person_id': r['id'], 'name': r['name'], 'title': r['title'], 'company': r['company'], 'no_current_job': bool(t['no_current_job']), 'previous_company': r['previous_company'],
             'experience': r['experience'], 'city': r['location'], 'key_skills': r['key_skills'][:120 if brief else 300], 'last_seen': r['last_seen'][:10], 'tag': tag_out(t),
             'searches': s[:3], 'more_searches': max(0, len(s) - 3), 'in_ats': ats.get(r['id']), 'cv': 'In the ATS' if r['id'] in ats else 'Seen on Naukri, CV not opened',
             'maybe_seen_twice': bool(r['maybe_same_as'])}
        people.append(x)
    group = lambda col, name: [{'name': r[1], 'people': r[2]} for r in conn.execute(
        "SELECT %s, %s, COUNT(*) AS n%s AND %s<>'' GROUP BY %s ORDER BY n DESC, 2 LIMIT %d" % (col, name, sql, col, col, 10 if brief else TOP), v)]
    n = conn.execute("SELECT COUNT(*) AS everyone, SUM(in_map) AS in_map, SUM(needs_check) AS check_tag, SUM(function='') AS not_clear FROM sa_tags WHERE company_id=?", (co,)).fetchone()
    out = {'total': total, 'offset': offset, 'next_offset': offset + len(rows) if offset + len(rows) < total else None, 'people': people,
           'by_company': group('t.company_key', 'MAX(p.company)'), 'by_city': [dict(x, name=x['name'].title()) for x in group('t.city', 't.city')],
           'counts': {k: n[k] or 0 for k in ('everyone', 'in_map', 'check_tag', 'not_clear')},
           'screenings_left_to_tag': conn.execute("SELECT COUNT(*) FROM ext_screen_runs r WHERE r.company_id=? AND NOT EXISTS (SELECT 1 FROM sa_tag_runs t WHERE t.run_id=r.id AND t.rev=?)", (co, TAG_REV)).fetchone()[0]}
    if not brief:
        from modules import sa_map_admin
        out.update(nearby=sa_map_admin.nearby_out(conn, co), unclear_ai=sa_map_admin.unclear_state(conn, co), functions=mt.FUNCTIONS, products=PRODUCTS, waiting=_waiting(conn, co), ai=_ai_state(conn, co),
                   jobs_without_function=[r[0] for r in conn.execute("SELECT DISTINCT m.role FROM sa_tag_runs t JOIN mandates m ON m.id=t.mandate_id AND m.owner_id=t.company_id WHERE t.company_id=? AND t.job_function='' LIMIT 10", (co,))])
    return out


# ══════════════════════════════════════════════════════════════════════════
#  Correcting a tag
# ══════════════════════════════════════════════════════════════════════════
def _person(conn, co, pid):
    r = conn.execute('SELECT * FROM sa_tags WHERE person_id=? AND company_id=?', (pid, co)).fetchone()
    if not r:
        raise Bad('This person is not in the talent map, or has no tags yet.', 404)
    return r


def _wanted(t, d):
    """(function, products) that the request asks for; what it leaves out stays."""
    f, p = t['function'], _unpack(t['products'])
    if 'function' in d:
        f = _pick(d['function'], mt.FUNCTIONS, 'function')
    if 'products' in d:
        if not isinstance(d['products'], list) or len(d['products']) > MAX_PRODUCTS:
            raise Bad('products must be a list with at most %d.' % MAX_PRODUCTS)
        p = [x for x in dict.fromkeys(_pick(x, PRODUCTS, 'product') for x in d['products']) if x]
    return f, p


def _write(conn, t, f, p):
    conn.execute("UPDATE sa_tags SET function=?, function_from='admin', products=?, product_from='admin', needs_check=0, in_map=?, labels=?, updated_at=? WHERE person_id=?",
                 (f, _pack(p), _in_map(f, _unpack(t['job_functions']), nearby(conn, t['company_id'])), _labels(f, p), ts(), t['person_id']))


@bp.route('/<int:pid>/tag', methods=['POST'])
@_admin
def set_tag(conn, co, pid):
    d = _body()
    if _via(d) == 'claude':
        raise Bad('Claude can only suggest a tag. The admin approves it on the ATS screen.', 403)
    _lock(conn)
    t = _person(conn, co, pid)
    f, p = _wanted(t, d)
    if not f:
        raise Bad('Choose a function first.')
    _write(conn, t, f, p)
    me = int(real_user_id() or 0)
    conn.execute("INSERT INTO sa_tag_log (company_id, person_id, status, old_function, old_products, new_function, new_products, created_by, via, created_at, decided_by, decided_at) VALUES (?,?,'done',?,?,?,?,?,'screen',?,?,?)",
                 (co, pid, t['function'], t['products'], f, _pack(p), me, ts(), me, ts()))
    conn.commit()
    return {'tag': tag_out(_person(conn, co, pid))}


@bp.route('/<int:pid>/suggest', methods=['POST'])
@_admin
def suggest(conn, co, pid):
    from modules.sa_check import _line
    d = _body()
    reason = _line(d.get('reason'))
    _lock(conn)
    t = _person(conn, co, pid)
    f, p = _wanted(t, d)
    if not f:
        raise Bad('Name the right function.')
    if (f, set(p)) == (t['function'], set(_unpack(t['products']))):
        raise Bad('The person already has exactly these tags.')
    if conn.execute("SELECT 1 FROM sa_tag_log WHERE company_id=? AND person_id=? AND status='suggested'", (co, pid)).fetchone():
        raise Bad('A suggestion for this person already waits for the admin.', 409)
    cur = conn.execute("INSERT INTO sa_tag_log (company_id, person_id, status, old_function, old_products, new_function, new_products, reason, created_by, via, created_at) VALUES (?,?,'suggested',?,?,?,?,?,?,?,?)",
                       (co, pid, t['function'], t['products'], f, _pack(p), reason, int(real_user_id() or 0), _via(d), ts()))
    conn.commit()
    return {'suggestion_id': cur.lastrowid, 'status': 'waits for the admin on the ATS screen, Naukri Talent Map', 'now': tag_out(t),
            'suggested': {'function': mt.FUNCTIONS[f], 'products': [PRODUCTS[k] for k in p] or ['not shown']}}


@bp.route('/suggestions/<int:sid>/<answer>', methods=['POST'])
@_admin
def answer_suggestion(conn, co, sid, answer):
    if _via(_body()) == 'claude':
        raise Bad('Only the admin can answer a suggestion, on the ATS screen.', 403)
    if answer not in ('yes', 'no'):
        raise Bad('The answer must be yes or no.')
    _lock(conn)
    s = conn.execute("SELECT * FROM sa_tag_log WHERE id=? AND company_id=? AND status='suggested'", (sid, co)).fetchone()
    if not s:
        raise Bad('This suggestion was already answered.', 409)
    t = _person(conn, co, s['person_id'])
    if answer == 'yes':
        _write(conn, t, s['new_function'], _unpack(s['new_products']))
    conn.execute('UPDATE sa_tag_log SET status=?, old_function=?, old_products=?, decided_by=?, decided_at=? WHERE id=?',
                 ('done' if answer == 'yes' else 'rejected', t['function'], t['products'], int(real_user_id() or 0), ts(), sid))
    conn.commit()
    return {'tag': tag_out(_person(conn, co, s['person_id']))}


@bp.route('/<int:pid>/history', methods=['GET'])
@_admin
def history(conn, co, pid):
    """Earlier tags of one person: old and new tag, who changed it and when."""
    _person(conn, co, pid)
    show = lambda f, p: [mt.FUNCTIONS.get(f, 'not clear')] + ([PRODUCTS[k] for k in _unpack(p) if k in PRODUCTS] or ['not shown'])
    return {'history': [{'status': r['status'], 'old': show(r['old_function'], r['old_products']), 'new': show(r['new_function'], r['new_products']), 'reason': r['reason'],
                         'by': r['who'] or '-', 'via': r['via'], 'at': r['decided_at'] or r['created_at']}
                        for r in conn.execute('SELECT l.*, u.display_name AS who FROM sa_tag_log l LEFT JOIN users u ON u.id=CASE WHEN l.decided_by>0 THEN l.decided_by ELSE l.created_by END '
                                              'WHERE l.company_id=? AND l.person_id=? ORDER BY l.id DESC LIMIT 20', (co, pid))]}


@pages.route('/sa-map-ui.js')
def sa_map_ui_js():
    with open(os.path.join(ROOT, 'sa-map-ui.js'), encoding='utf-8') as fh:
        return Response(fh.read(), mimetype='application/javascript', headers={'Cache-Control': 'no-cache'})
