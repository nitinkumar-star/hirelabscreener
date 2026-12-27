"""
Naukri search screening — "which of these profiles is worth opening?"

Used by the HireLab Chrome extension on a Naukri Resdex search-results page.
The recruiter presses "Analyze this page"; the extension reads the result cards
that are on screen and sends them here in small batches. DeepSeek judges each
card against ONE mandate (its JD, skills, CTC budget and the recruiter's own
screening rules for that mandate) and returns open / maybe / skip, a score and
a one-line reason.

The recruiter can also chat with the screener ("ignore EPC contractors",
"10+ yrs only for this one"). The chat turns into a short list of rules that
is saved PER MANDATE and used on every later analysis of that mandate.

Design rules
  - Additive only: two new tables, no change to any existing table.
  - Nothing a candidate wrote is stored. Profile text lives only for the length
    of the request; phone numbers and e-mail addresses are removed before the
    text leaves for DeepSeek.
  - Same access rules as the rest of the extension: logged-in session, mandate
    of the caller's own company, recruiter scope enforced by modules/access.py
    (mandate_id in the query/body) and re-checked here.
  - The DeepSeek key never leaves the server; usage is logged by call_deepseek.

Routes (all JSON, all under /api/extension/screen)
  GET  /state?mandate_id=            rules, chat history, mandate summary
  POST /                {mandate_id, profiles:[{key,name,text}]}  -> results
  POST /chat            {mandate_id, message, context?}           -> reply + rules
  POST /rules           {mandate_id, rules:[...]}                  manual edit / clear
"""

import re
import json
import time
import threading
from functools import wraps
from flask import Blueprint, request, jsonify, session

from modules.shared import get_db, ts, effective_company_id, real_user_id, is_company_admin, _core
from modules import register_migration

bp = Blueprint('naukri_screen', __name__, url_prefix='/api/extension/screen')

MAX_PROFILES_PER_CALL = 12
MAX_PROFILE_CHARS = 1800
MAX_RULES = 25
MAX_RULE_CHARS = 240
MAX_CHAT_KEEP = 40
SCREEN_LIMIT, CHAT_LIMIT, WINDOW = 150, 40, 600   # per user per 10 minutes

_rl = {}
_rl_lock = threading.Lock()


@register_migration
def _migrate_naukri_screen(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS ext_screen_rules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL DEFAULT 0,
        mandate_id INTEGER NOT NULL,
        rules TEXT DEFAULT '[]',
        chat TEXT DEFAULT '[]',
        updated_by INTEGER DEFAULT 0,
        updated_at TEXT DEFAULT '',
        UNIQUE(company_id, mandate_id)
    )''')
    conn.execute('''CREATE TABLE IF NOT EXISTS ext_screen_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER DEFAULT 0,
        user_id INTEGER DEFAULT 0,
        mandate_id INTEGER DEFAULT 0,
        kind TEXT DEFAULT '',
        n_profiles INTEGER DEFAULT 0,
        n_open INTEGER DEFAULT 0,
        n_maybe INTEGER DEFAULT 0,
        n_skip INTEGER DEFAULT 0,
        created_at TEXT DEFAULT ''
    )''')
    # Naukri's own profile reference, saved when a profile is pushed from the
    # extension, so a later search page can recognise that exact profile.
    try:
        conn.execute("ALTER TABLE candidates ADD COLUMN naukri_ref TEXT DEFAULT ''")
    except Exception:
        pass  # already exists
    conn.commit()


# ══════════════════════════════════════════════════════════════════════════
#  PURE HELPERS  (unit tested without a database)
# ══════════════════════════════════════════════════════════════════════════
_EMAIL = re.compile(r'[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}')
# 10-digit Indian mobiles with optional +91/0 prefix and separators, and any
# other long digit run that looks like a phone number.
_PHONE = re.compile(r'(?<!\d)(?:\+?91[\s\-]?|0)?[6-9]\d{2}[\s\-]?\d{3}[\s\-]?\d{4}(?!\d)')
_LONGNUM = re.compile(r'(?<!\d)\d[\d\s\-]{9,}\d(?!\d)')


def redact(text):
    """Remove e-mail addresses and phone numbers; collapse whitespace."""
    t = str(text or '')
    t = _EMAIL.sub('[email]', t)
    t = _PHONE.sub('[phone]', t)
    t = _LONGNUM.sub('[number]', t)
    t = re.sub(r'[ \t\r\f\v]+', ' ', t)
    t = re.sub(r'\n\s*\n+', '\n', t)
    return t.strip()


def rule_text(r):
    """One rule without its bullet or number."""
    s = re.sub(r'^\s*(?:[-*•]|\d+[.)])\s*', '', str(r or '')).strip()
    return re.sub(r'\s+', ' ', s)


def rules_problem(rules):
    """Why this list cannot be saved as it is, or ''. clean_rules() would cut it without a word."""
    items = [rule_text(r) for r in (re.split(r'\n+', rules) if isinstance(rules, str) else rules or [])]
    long = [s for s in items if len(s) > MAX_RULE_CHARS]
    if long:
        return 'Not saved: a rule can have at most %d characters. Shorten this one: "%s..."' % (MAX_RULE_CHARS, long[0][:60])
    n = len({s.lower() for s in items if s})
    if n > MAX_RULES:
        return 'Not saved: this job can have %d rules, this would make %d. Remove one first.' % (MAX_RULES, n)
    return ''


def clean_rules(rules):
    """A list of short, unique, non-empty rule strings."""
    out, seen = [], set()
    if isinstance(rules, str):
        rules = [r for r in re.split(r'\n+', rules)]
    for r in rules or []:
        s = rule_text(r)[:MAX_RULE_CHARS]
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
        if len(out) >= MAX_RULES:
            break
    return out


VERDICTS = ('open', 'maybe', 'skip')


def normalize_results(raw, keys):
    """Map DeepSeek's answer back onto the keys we sent. Anything missing or
    malformed becomes an explicit 'unknown' — never a silent skip."""
    items = []
    if isinstance(raw, dict):
        items = raw.get('results') or raw.get('profiles') or []
    elif isinstance(raw, list):
        items = raw
    by_key = {}
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        k = str(it.get('key') or it.get('id') or '').strip()
        if k not in keys or k in by_key:
            continue
        v = str(it.get('verdict') or '').strip().lower()
        if v not in VERDICTS:
            v = {'yes': 'open', 'strong': 'open', 'no': 'skip', 'reject': 'skip'}.get(v, '')
        try:
            sc = int(round(float(it.get('score'))))
        except (TypeError, ValueError):
            sc = None
        if sc is not None:
            sc = max(0, min(100, sc))
        if not v and sc is not None:
            v = 'open' if sc >= 70 else 'maybe' if sc >= 45 else 'skip'
        if not v:
            continue
        if sc is None:
            sc = {'open': 75, 'maybe': 55, 'skip': 20}[v]
        by_key[k] = {'key': k, 'verdict': v, 'score': sc,
                     'reason': re.sub(r'\s+', ' ', str(it.get('reason') or '')).strip()[:200],
                     'flags': [str(f)[:40] for f in (it.get('flags') or []) if f][:4]
                     if isinstance(it.get('flags'), list) else []}
    out = []
    for k in keys:
        out.append(by_key.get(k) or {'key': k, 'verdict': 'unknown', 'score': None,
                                     'reason': 'The AI did not return a verdict for this profile.',
                                     'flags': []})
    return out


def _num(v):
    try:
        f = float(v or 0)
        return f if f > 0 else 0
    except (TypeError, ValueError):
        return 0


def job_brief(core, m):
    """Everything the screener needs to know about the job, as plain text."""
    def get(k, d=''):
        try:
            v = m[k]
        except (IndexError, KeyError):
            return d
        return d if v is None else v
    try:
        base = core.mandate_jd_text(m)
    except Exception:
        base = 'Role: %s\nClient: %s\nJob Description:\n%s' % (get('role'), get('client'), get('jd'))
    extra = []
    emin, emax = _num(get('exp_min', 0)), _num(get('exp_max', 0))
    if emin or emax:
        extra.append('Experience required: %s-%s years' % (('%g' % emin) if emin else '?', ('%g' % emax) if emax else '?'))
    elif str(get('experience', '') or '').strip():
        extra.append('Experience required: %s' % str(get('experience')).strip())
    intent = str(get('search_intent', '') or '').strip()
    if intent:
        extra.append('Hiring intent (from the recruiter): ' + intent)
    sop = str(get('sop_text', '') or '').strip()
    if sop:
        extra.append('Screening SOP:\n' + sop[:1500])
    text = base + ('\n' + '\n'.join(extra) if extra else '')
    return text[:9000]


def budget_line(m, core=None):
    try:
        cmin, cmax = _num(m['ctc_min']), _num(m['ctc_max'])
    except Exception:
        cmin = cmax = 0
    if cmax:
        return ('CTC budget for this job: %s-%g LPA. HARD FILTER: if the card shows a CURRENT CTC above %g LPA, '
                'the verdict is "skip" with reason starting "CTC above budget" — unless a recruiter rule below '
                'relaxes the budget.' % (('%g' % cmin) if cmin else '0', cmax, cmax))
    return 'No CTC budget is set for this job, so do not filter on CTC.'


SCREEN_PROMPT = """You are a senior recruiter at HireLab, an agency hiring for Solar, Electrical and Renewable-energy companies in India.
You are looking at a page of Naukri Resdex SEARCH RESULTS (short candidate cards, not full CVs) for ONE job.
Opening a full profile costs the recruiter time, so for every card decide whether it is worth opening.

verdict:
  "open"  - clearly matches the core of the job (right kind of role/domain, experience in range, budget fits). Open it.
  "maybe" - plausible but something important is unclear or slightly off. Open only if time permits.
  "skip"  - clear mismatch on something that matters (wrong domain/function, far outside experience, over budget, breaks a recruiter rule).
score: 0-100, how strong a fit the card looks (open is usually >= 70, maybe 45-69, skip < 45).
reason: ONE short line, max 18 words, naming the decisive fact (e.g. "8 yrs solar EPC site execution, Gujarat, 9 LPA - fits").
flags: up to 3 very short tags such as "over budget", "exp low", "relocation", "rule: no EPC".

Be strict and realistic: a page of search results usually has only a few genuinely strong profiles. Do not reward keyword stuffing;
judge the actual roles, industry and seniority shown. Judge ONLY from the card text; never invent facts. If the card is too thin to judge, use "maybe" and say what is missing.
The recruiter's rules OVERRIDE your general judgement whenever they apply.

{budget}

JOB BREAKDOWN (agreed with the recruiter; a card that clearly lacks a CORE item is at best "maybe", usually "skip";
a card matching a NOT THIS look-alike is "skip"):
{breakdown}

RECRUITER'S RULES FOR THIS JOB:
{rules}

THE JOB:
{job}

Reply with ONLY a JSON object: {{"results": [{{"key": "<key exactly as given>", "verdict": "open|maybe|skip", "score": 0-100, "reason": "...", "flags": ["..."]}}]}} with one entry per card, in the same order."""


# v2 (Nov 2026): the AI no longer picks the 0-100 score. It answers three
# fixed questions per card on an absolute scale; the numbers (experience,
# CTC, employer) are read in code (modules/card_facts.py) and the final score
# comes from ONE formula, so a 70 means the same in every batch.
SCREEN_PROMPT_V2 = """You are a senior recruiter at HireLab, an agency hiring for Solar, Electrical, Automation, Data Center and Renewable-energy companies in India.
You are looking at Naukri Resdex SEARCH RESULT cards (short summaries, not full CVs) for ONE job, and you rate each card on a FIXED scale.
Rate every card on its own against the job — never relative to the other cards in this message.

role_fit (0-4): is the person's CURRENT role the same kind of job?
   4 = same function and level (e.g. switchgear sales engineer for a switchgear sales job)
   3 = same function, level or product slightly off
   2 = related function that could switch (e.g. pre-sales/application for a sales job)
   1 = weakly related
   0 = different kind of job altogether (e.g. civil site engineer for a sales job) -> the card will be skipped
domain_fit (0-4): does the person work in the same industry / product line as the job?
   4 = same product line (or a TARGET company)   3 = close product line   2 = same broad industry   1 = loosely related   0 = unrelated industry
core_fit (0-3): how many CORE requirements does the card visibly show (titles, skills, employer type)?
   3 = all or nearly all   2 = most   1 = some   0 = none visible
rule_break: "" or the recruiter rule / NOT-THIS item the card clearly breaks (quote it briefly). Only when it CLEARLY breaks it.
budget_ok_by_rule: true ONLY if a recruiter rule below explicitly allows going above the CTC budget for this card; else false.
reason: ONE short line, max 18 words, naming the decisive facts (e.g. "Area sales mgr, LV switchgear, Schneider dealer channel, NCR").
flags: up to 3 very short tags (e.g. "job hopper", "dealer side", "no OEM exp").

Each card starts with CODE-READ FACTS (experience, CTC, notice, employer class) read by a program from the card. Trust them for numbers;
do not re-judge experience, CTC or location yourself — the program scores those. Judge ONLY from the card; never invent facts.
If a card is too thin to judge a question, give the middle value and say what is missing in the reason.
The recruiter's rules and past decisions OVERRIDE your general judgement whenever they apply.

{budget}

JOB BREAKDOWN (agreed with the recruiter):
{breakdown}

RECRUITER'S RULES FOR THIS JOB:
{rules}
{past}
THE JOB:
{job}

Reply with ONLY a JSON object: {{"results": [{{"key": "<key exactly as given>", "role_fit": 0-4, "domain_fit": 0-4, "core_fit": 0-3, "rule_break": "", "budget_ok_by_rule": false, "reason": "...", "flags": ["..."]}}]}} with one entry per card, in the same order."""


def rubric_items(raw, keys):
    """{key: ai_item} for answers in the v2 rubric format; {} when the reply
    is in the old verdict/score format (then the old mapping is used)."""
    items = []
    if isinstance(raw, dict):
        items = raw.get('results') or raw.get('profiles') or []
    elif isinstance(raw, list):
        items = raw
    out = {}
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict) or 'role_fit' not in it:
            continue
        k = str(it.get('key') or it.get('id') or '').strip()
        if k in keys and k not in out:
            out[k] = it
    return out


def past_decisions(conn, mid, n=10):
    """The recruiter's own verdicts on this job (from the training buttons),
    disagreements with the AI first — the strongest signal of how they think."""
    try:
        rows = conn.execute(
            "SELECT card_text, my_verdict, ai_verdict, reason, downloaded FROM screen_feedback "
            "WHERE company_id=? AND mandate_id=? AND my_verdict IN ('open','skip') AND card_text<>'' "
            "ORDER BY (CASE WHEN ai_verdict != my_verdict THEN 0 ELSE 1 END), id DESC LIMIT ?",
            (effective_company_id(), mid, n)).fetchall()
    except Exception:
        return ''     # feedback table not created yet
    lines = []
    for r in rows:
        card = ' / '.join([l.strip() for l in str(r['card_text'] or '').split('\n') if l.strip()][:5])[:260]
        why = (' — because: ' + re.sub(r'\s+', ' ', str(r['reason']))[:140]) if r['reason'] else ''
        lines.append('- %s => RECRUITER: %s%s%s' % (card, 'OPEN' if r['my_verdict'] == 'open' else 'SKIP',
                                                  ' (downloaded CV)' if r['downloaded'] else '', why))
    if not lines:
        return ''
    return '\nRECRUITER\'S OWN PAST DECISIONS ON THIS JOB (learn this pattern; it outranks your judgement):\n' + '\n'.join(lines) + '\n'


CHAT_PROMPT = """You maintain the screening rules a recruiter uses to judge Naukri search-result cards for ONE job.
The recruiter writes in English, Hindi or Hinglish. They may (a) add, change or remove a rule, (b) ask why a profile got a verdict, or (c) ask something else.

Current rules (numbered):
{rules}

{budget}

The job:
{job}
{context}
Reply with ONLY a JSON object:
{{"reply": "<short answer to the recruiter, in the same language style they used, max 60 words>",
  "rules": ["<the COMPLETE updated rule list>"],
  "changed": true|false}}
Rules must be short, specific and checkable from a search-result card, written in English, one idea per rule
(e.g. "Skip candidates whose current company is an EPC contractor", "Minimum 6 years in solar O&M", "Budget may stretch to 18 LPA for strong profiles").
Keep every existing rule the recruiter did not ask to change. If the message only asks a question, return the rules unchanged with "changed": false.
Never invent requirements the recruiter did not state."""


# ══════════════════════════════════════════════════════════════════════════
#  DB helpers
# ══════════════════════════════════════════════════════════════════════════
def _rate_ok(kind, uid, limit):
    now = time.time()
    k = (kind, uid)
    with _rl_lock:
        q = [t for t in _rl.get(k, []) if now - t < WINDOW]
        if len(q) >= limit:
            _rl[k] = q
            return False
        q.append(now)
        _rl[k] = q
        return True


def _load_mandate(conn, mid_raw):
    """(mandate_row, error_response) for the caller's company and scope."""
    if mid_raw in (None, '', 'central'):
        return None, (jsonify({'ok': False, 'error': 'Pick a mandate in the HireLab extension first.'}), 400)
    try:
        mid = int(mid_raw)
    except (TypeError, ValueError):
        return None, (jsonify({'ok': False, 'error': 'Invalid mandate_id'}), 400)
    m = conn.execute('SELECT * FROM mandates WHERE id=? AND owner_id=?', (mid, effective_company_id())).fetchone()
    if not m:
        return None, (jsonify({'ok': False, 'error': 'Mandate not found, or it is not yours.'}), 404)
    try:
        from modules.access import can_see_mandate
        if not can_see_mandate(conn, mid):
            return None, (jsonify({'ok': False, 'error': 'This mandate is not assigned to you.'}), 403)
    except ImportError:
        pass
    return m, None


def _get_state(conn, mid):
    r = conn.execute('SELECT rules, chat, updated_at, updated_by FROM ext_screen_rules WHERE company_id=? AND mandate_id=?',
                     (effective_company_id(), mid)).fetchone()
    if not r:
        return [], [], '', 0
    try:
        rules = json.loads(r['rules'] or '[]')
    except Exception:
        rules = []
    try:
        chat = json.loads(r['chat'] or '[]')
    except Exception:
        chat = []
    return clean_rules(rules), chat if isinstance(chat, list) else [], r['updated_at'] or '', r['updated_by'] or 0


def _save_state(conn, mid, rules, chat, via='extension'):
    conn.execute('''INSERT INTO ext_screen_rules (company_id, mandate_id, rules, chat, updated_by, updated_at)
                    VALUES (?,?,?,?,?,?)
                    ON CONFLICT(company_id, mandate_id) DO UPDATE SET
                      rules=excluded.rules, chat=excluded.chat,
                      updated_by=excluded.updated_by, updated_at=excluded.updated_at''',
                 (effective_company_id(), mid, json.dumps(clean_rules(rules)),
                  json.dumps((chat or [])[-MAX_CHAT_KEEP:]), int(real_user_id() or 0), ts()))
    try:                                     # who changed which rule (modules/ra_rules.py)
        from modules.ra_rules import mirror
        conn.execute('SAVEPOINT rule_history')
        mirror(conn, effective_company_id(), mid, via)
        conn.execute('RELEASE rule_history')
    except Exception as e:                   # the rules are saved; the history catches up when it is opened
        print('[naukri-screen] rule history not saved: %s: %s' % (type(e).__name__, e))
        try:
            conn.execute('ROLLBACK TO rule_history')
            conn.execute('RELEASE rule_history')
        except Exception:
            pass
    conn.commit()


def _deepseek_key(core):
    try:
        return (core.get_setting('deepseek_api_key') or '').strip()
    except Exception:
        return ''


def _ask_deepseek(core, key, system, user, max_tokens, endpoint, timeout=60):
    payload = {'model': 'deepseek-chat', 'temperature': 0, 'max_tokens': max_tokens,
               'response_format': {'type': 'json_object'},
               'messages': [{'role': 'system', 'content': system},
                            {'role': 'user', 'content': user}]}
    resp = core.call_deepseek(key, payload, timeout=timeout, endpoint=endpoint)
    if resp.status_code != 200:
        raise RuntimeError('DeepSeek returned HTTP %s' % resp.status_code)
    raw = resp.json()['choices'][0]['message']['content']
    j = _parse(core, raw)
    if j is None:
        raise ValueError('DeepSeek reply was not JSON')
    return j


SCREEN_CHUNK = 5          # cards per DeepSeek call (a batch of 10-12 is split)
SCREEN_TIMEOUT = 60       # seconds per call; one retry


def _screen_chunk(core, key, system, chunk, facts):
    """(raw, None) or (None, exc). One retry on timeout / HTTP error / bad JSON."""
    from modules import card_facts as cf
    from modules.sa_map import AI_EXTRA_TOKENS, AI_MARK
    user = 'CARDS:\n' + '\n\n'.join('[key: %s]\n%s\n%s' % (c['key'], cf.facts_line(facts[c['key']]), c['text'])
                                      for c in chunk)
    last = None
    for attempt in range(2):
        try:
            return _ask_deepseek(core, key, system, user, max_tokens=200 + (130 + (AI_EXTRA_TOKENS if AI_MARK in system else 0)) * len(chunk),
                                 endpoint='naukri-screen', timeout=SCREEN_TIMEOUT), None
        except Exception as exc:
            if type(exc).__name__ == 'TokenCapError':
                return None, exc
            print('[naukri-screen] chunk of %d failed (try %d): %s: %s' % (len(chunk), attempt + 1, type(exc).__name__, exc))
            last = exc
    return None, last


def _screen_chunks(core, key, system, chunks, facts):
    if len(chunks) == 1:
        return [_screen_chunk(core, key, system, chunks[0], facts)]
    from concurrent.futures import ThreadPoolExecutor
    from flask import copy_current_request_context

    def make(ch):
        # each thread gets its OWN copy of the request context (a shared one
        # breaks Flask's context variables when calls overlap)
        @copy_current_request_context
        def run():
            return _screen_chunk(core, key, system, ch, facts)
        return run
    jobs = [make(ch) for ch in chunks]
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        return list(pool.map(lambda f: f(), jobs))


def _parse(core, raw):
    """json.loads first: the core parse_json tries '[' before '{', so an object
    that contains a list (our {"results": [...]}) would come back as the list."""
    try:
        return json.loads(raw)
    except Exception:
        pass
    s, e = raw.find('{'), raw.rfind('}')
    if 0 <= s < e:
        try:
            return json.loads(raw[s:e + 1])
        except Exception:
            pass
    return core.parse_json(raw) if hasattr(core, 'parse_json') else None


def _rules_text(rules):
    return '\n'.join('%d. %s' % (i + 1, r) for i, r in enumerate(rules)) if rules else '(none yet)'


def _err(msg, code):
    return jsonify({'ok': False, 'error': msg}), code


class ScreenError(Exception):
    """A screening step failed with a message for the recruiter and an HTTP
    code. Raised by the shared functions (screen_cards, assistant.split_page)
    so the extension routes and the Screen Naukri Page answer the same way."""
    def __init__(self, msg, code=400, kind=''):
        Exception.__init__(self, msg)
        self.msg, self.code, self.kind = msg, code, kind

    def response(self):
        body = {'ok': False, 'error': self.msg}
        if self.kind:
            body['kind'] = self.kind
        return jsonify(body), self.code


def ai_error_info(exc):
    """(message, http_code) for an AI failure."""
    if type(exc).__name__ == 'TokenCapError':
        return 'Your AI usage cap for this period is reached. Ask the admin to raise it.', 429
    print('[naukri-screen] DeepSeek failed: %s: %s' % (type(exc).__name__, exc))
    return 'The AI could not analyse this right now (%s). Try again in a moment.' % type(exc).__name__, 502


def _ai_error(core, exc):
    return _err(*ai_error_info(exc))


# ══════════════════════════════════════════════════════════════════════════
#  ROUTES
# ══════════════════════════════════════════════════════════════════════════
def _ext_route(fn):
    """CORS preflight answered before any auth; then the same 401 JSON the
    other extension routes give, which background.js turns into 'log in'."""
    @wraps(fn)
    def inner(*a, **kw):
        if request.method == 'OPTIONS':
            return ('', 204)
        if not session.get('user_id'):
            return jsonify({'ok': False, 'error': 'auth_required',
                            'message': 'Please log into HireLab in this browser first.'}), 401
        try:
            return fn(*a, **kw)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            # audit 5.6: the details stay in the server log, not in the reply
            return jsonify({'ok': False, 'error': 'Screening failed on the server (%s). Please try again; '
                            'if it keeps happening, tell your admin.' % type(exc).__name__}), 500
    return inner


@bp.route('/state', methods=['GET', 'OPTIONS'])
@_ext_route
def screen_state():
    core = _core()
    conn = get_db()
    try:
        m, err = _load_mandate(conn, request.args.get('mandate_id'))
        if err:
            return err
        rules, chat, upd_at, upd_by = _get_state(conn, m['id'])
        who = ''
        if upd_by:
            u = conn.execute('SELECT display_name, username FROM users WHERE id=?', (upd_by,)).fetchone()
            who = ((u['display_name'] or u['username']) if u else '') or ''
        has_jd = any(str(core._row_get(m, k, '') or '').strip()
                     for k in ('jd', 'boolean_query', 'must_have_skills', 'search_intent'))
        return jsonify({'ok': True,
                        'mandate': {'id': m['id'], 'role': m['role'], 'client': m['client'],
                                    'ctc_min': _num(m['ctc_min']), 'ctc_max': _num(m['ctc_max']),
                                    'has_jd': has_jd},
                        'rules': rules, 'chat': chat[-MAX_CHAT_KEEP:],
                        'updated_at': upd_at, 'updated_by': who,
                        'ai_available': bool(_deepseek_key(core))})
    finally:
        conn.close()


def clean_profiles(profiles):
    """(clean [{key, text}], keys) from the cards a caller sent: redacted,
    cut to MAX_PROFILE_CHARS, no duplicates, no near-empty cards."""
    clean, keys = [], []
    for p in profiles or []:
        if not isinstance(p, dict):
            continue
        k = str(p.get('key') or '').strip()[:80]
        txt = redact(p.get('text'))[:MAX_PROFILE_CHARS]
        if not k or k in keys or len(txt) < 20:
            continue
        keys.append(k)
        clean.append({'key': k, 'text': txt})
    return clean, keys


def screen_cards(conn, core, m, profiles, string_id=None):
    """Screen one batch of cards (any size; the extension sends <= 12) against
    mandate row m. The single implementation behind POST /api/extension/screen
    and the Screen Naukri Page (modules/screen_page.py).
    string_id: the search string the page belongs to; None = look it up now.
    Returns {results, rules_used, duplicates, analysis_id, export_url, run_id};
    raises ScreenError."""
    clean, keys = clean_profiles(profiles)
    if not clean:
        raise ScreenError('The profile cards on this page had no readable text.', 400)
    key = _deepseek_key(core)
    if not key:
        raise ScreenError('DeepSeek is not set up. Add the DeepSeek API key in ATS Settings.', 400)
    uid = int(real_user_id() or 0)
    if not _rate_ok('screen', uid, SCREEN_LIMIT):
        raise ScreenError('Too many analyses in the last 10 minutes. Wait a little and retry.', 429)
    if string_id is None:                    # before the AI call: it may take a minute
        from modules.ra_search import string_for_page
        string_id = string_for_page(conn, m['id'])
    rules, _chat, _a, _b = _get_state(conn, m['id'])
    from modules.ra_rules import for_ai
    ai_rules = for_ai(conn, m['id'], rules)  # + the family's and the company's rules
    from modules import card_facts as cf
    prof = {}
    try:
        from modules.job_profile import ensure, profile_text
        got = ensure(conn, core, m, create=True)
        prof = (got or {}).get('profile') or {}
        breakdown = profile_text(prof) or '(not available)'
    except Exception as exc:
        print('[naukri-screen] breakdown unavailable for mandate %s: %s' % (m['id'], exc))
        breakdown = '(not available)'
    limits = dict(prof.get('limits') or {})
    for k in ('exp_min', 'exp_max', 'ctc_max'):
        if _num(m[k] if k in m.keys() else 0):
            limits[k] = _num(m[k])
    if not limits.get('locations') and 'location' in m.keys() and str(m['location'] or '').strip():
        limits['locations'] = [x.strip() for x in re.split(r'[,;/]', str(m['location'])) if x.strip()]
    from modules.match_text import resolve_companies
    companies = resolve_companies(prof.get('companies'), m['client'] if 'client' in m.keys() else '')
    facts = {c['key']: cf.card_facts(c['text'], limits, companies) for c in clean}
    from modules import ma_limits
    client_limits = ma_limits.active(conn, m['owner_id'], m['client'] if 'client' in m.keys() else '')
    for c in clean if client_limits else ():
        facts[c['key']].update(ma_limits.on_card(client_limits, c['text']))
    system = SCREEN_PROMPT_V2.format(budget=budget_line(m), rules=ai_rules['text'], job=job_brief(core, m),
                                     breakdown=breakdown, past=past_decisions(conn, m['id']))
    from modules import sa_map
    if sa_map.ai_on():                       # function and product tags in the same answer
        system += sa_map.AI_PROMPT
    relaxed_ok = cf.rules_mention_budget(ai_rules['rules'])

    def build(chunk_keys, raw):
        rub = rubric_items(raw, chunk_keys)
        if not rub:
            return normalize_results(raw, chunk_keys)
        out = []
        for k in chunk_keys:
            it = rub.get(k)
            if not it:
                out.append({'key': k, 'verdict': 'unknown', 'score': None,
                            'reason': 'The AI did not return a verdict for this profile.', 'flags': []})
                continue
            r = cf.combine(it, facts[k], limits, budget_relaxed=relaxed_ok and bool(it.get('budget_ok_by_rule')))
            r['key'] = k
            tags = sa_map.from_answer(it)
            if tags:
                r['tags'] = tags
            out.append(r)
        return out

    # Small chunks in parallel, each retried once: one slow DeepSeek answer
    # for a whole batch used to time out and fail all of it (HTTP 502).
    chunks = [clean[x:x + SCREEN_CHUNK] for x in range(0, len(clean), SCREEN_CHUNK)]
    got = _screen_chunks(core, key, system, chunks, facts)
    results, failed, last_exc = [], 0, None
    for chunk, (raw, exc) in zip(chunks, got):
        ck = [c['key'] for c in chunk]
        if exc is None:
            results.extend(build(ck, raw))
            continue
        if type(exc).__name__ == 'TokenCapError':
            raise ScreenError(*ai_error_info(exc))
        failed += 1
        last_exc = exc
        results.extend({'key': k, 'verdict': 'unknown', 'score': None, 'flags': ['ai timeout'],
                        'reason': 'The AI did not answer in time for this profile. Press Screen again to retry it.'}
                       for k in ck)
    if failed == len(chunks):
        raise ScreenError(*ai_error_info(last_exc))
    order = {k: n for n, k in enumerate(keys)}
    results.sort(key=lambda r: order.get(r['key'], 0))
    try:
        n_dupes = mark_dupes(conn, m, profiles, results)
    except Exception as exc:
        print('[naukri-screen] duplicate check failed: %s: %s' % (type(exc).__name__, exc))
        n_dupes = 0
    for r in results:
        f = facts.get(r['key']) or {}
        r['facts'] = {'exp': f.get('exp'), 'ctc': f.get('ctc'), 'notice': f.get('notice'),
                      'company': f.get('company'), 'company_name': f.get('company_name')}
    # Keep the analysis so it can be exported and checked with Claude (modules/screen_runs.py).
    analysis_id, export_url, info = 0, '', {}
    try:
        from modules.screen_runs import save_run
        analysis_id = save_run(conn, m, profiles, clean, results, system, rules, limits, string_id, info, ai_rules['book'])
        if analysis_id:
            import os as _os
            base = (_os.environ.get('PUBLIC_BASE_URL') or request.host_url).rstrip('/')
            export_url = '%s/api/screen-runs/%s?format=md&download=1' % (base, analysis_id)
    except Exception as exc:
        print('[naukri-screen] analysis not kept: %s' % exc)
    cnt = {v: sum(1 for r in results if r['verdict'] == v) for v in VERDICTS}
    try:
        conn.execute('INSERT INTO ext_screen_log (company_id, user_id, mandate_id, kind, n_profiles, n_open, n_maybe, n_skip, created_at) '
                     'VALUES (?,?,?,?,?,?,?,?,?)',
                     (effective_company_id(), uid, m['id'], 'screen', len(clean), cnt['open'], cnt['maybe'], cnt['skip'], ts()))
        conn.commit()
    except Exception as e:
        print('[naukri-screen] log failed: %s' % e)
    return {'results': results, 'rules_used': len(ai_rules['rules']), 'duplicates': n_dupes,
            'analysis_id': analysis_id, 'export_url': export_url, 'run_id': info.get('run_id') or 0}


@bp.route('', methods=['POST', 'OPTIONS'], strict_slashes=False)
@_ext_route
def screen_profiles():
    core = _core()
    d = request.get_json(silent=True) or {}
    profiles = d.get('profiles') or []
    if not isinstance(profiles, list) or not profiles:
        return _err('No profiles were read from the page.', 400)
    if len(profiles) > MAX_PROFILES_PER_CALL:
        return _err('Send at most %d profiles per call.' % MAX_PROFILES_PER_CALL, 400)
    if not clean_profiles(profiles)[0]:
        return _err('The profile cards on this page had no readable text.', 400)
    conn = get_db()
    try:
        m, err = _load_mandate(conn, d.get('mandate_id'))
        if err:
            return err
        try:
            out = screen_cards(conn, core, m, profiles)
        except ScreenError as e:
            return e.response()
        return jsonify({'ok': True, 'results': out['results'], 'rules_used': out['rules_used'],
                        'duplicates': out['duplicates'],
                        'mandate_role': m['role'], 'mandate_client': m['client'],
                        'analysis_id': out['analysis_id'], 'export_url': out['export_url']})
    finally:
        conn.close()


@bp.route('/chat', methods=['POST', 'OPTIONS'])
@_ext_route
def screen_chat():
    core = _core()
    d = request.get_json(silent=True) or {}
    msg = str(d.get('message') or '').strip()[:1200]
    if not msg:
        return _err('Type a message first.', 400)
    conn = get_db()
    try:
        m, err = _load_mandate(conn, d.get('mandate_id'))
        if err:
            return err
        key = _deepseek_key(core)
        if not key:
            return _err('DeepSeek is not set up. Add the DeepSeek API key in ATS Settings.', 400)
        uid = int(real_user_id() or 0)
        if not _rate_ok('chat', uid, CHAT_LIMIT):
            return _err('Too many chat messages in the last 10 minutes. Wait a little and retry.', 429)
        rules, chat, _a, _b = _get_state(conn, m['id'])

        ctx, shared = '', set()
        from modules import ra_rules
        book = ra_rules.for_ai(conn, m['id'], rules)['book']
        if book:
            shared = {ra_rules.key(r['text']) for r in book['rules']} - {ra_rules.key(r) for r in rules}
        items = d.get('context') if isinstance(d.get('context'), list) else []
        if items:
            lines = []
            for it in items[:40]:
                if not isinstance(it, dict):
                    continue
                lines.append('- %s: %s (%s) %s' % (redact(it.get('name'))[:60], str(it.get('verdict') or '')[:8],
                                                   str(it.get('score') or ''), redact(it.get('reason'))[:160]))
            if lines:
                ctx = '\nLatest verdicts on the recruiter\'s screen:\n' + '\n'.join(lines) + '\n'

        if book and is_company_admin():
            ctx += '\nCompany rules that also apply. They are kept elsewhere: never add them to the list.\n' + book['text'] + '\n'

        history = []
        for h in chat[-10:]:
            role = 'assistant' if h.get('role') == 'ai' else 'user'
            history.append({'role': role, 'content': str(h.get('text') or '')[:600]})

        system = CHAT_PROMPT.format(rules=_rules_text(rules), budget=budget_line(m),
                                    job=job_brief(core, m)[:5000], context=ctx)
        payload_msgs = [{'role': 'system', 'content': system}] + history + [{'role': 'user', 'content': msg}]
        try:
            payload = {'model': 'deepseek-chat', 'temperature': 0, 'max_tokens': 900,
                       'response_format': {'type': 'json_object'}, 'messages': payload_msgs}
            resp = core.call_deepseek(key, payload, timeout=45, endpoint='naukri-screen-chat')
            if resp.status_code != 200:
                raise RuntimeError('DeepSeek returned HTTP %s' % resp.status_code)
            raw = resp.json()['choices'][0]['message']['content']
            j = _parse(core, raw)
            if not isinstance(j, dict):
                raise ValueError('DeepSeek reply was not a JSON object')
        except Exception as exc:
            return _ai_error(core, exc)

        reply = re.sub(r'\s+', ' ', str(j.get('reply') or '')).strip()[:600] or 'Done.'
        new_rules, problem = rules, ''
        if isinstance(j.get('rules'), list):
            problem = rules_problem(j['rules'])
            if not problem:
                new_rules = clean_rules([r for r in j['rules'] if ra_rules.key(rule_text(r)) not in shared])
            elif not j.get('changed'):
                problem = ''
        now_rules, chat, _a, _b = _get_state(conn, m['id'])      # the AI took a while: did someone else change them?
        if now_rules != rules:
            if new_rules != rules:
                problem = 'Not saved: the rules were changed by someone else just now. Please send it again.'
            rules = new_rules = now_rules
        if problem:
            reply = problem
        changed = new_rules != rules
        # A question must never wipe the list: an empty answer with no explicit
        # change keeps what was there.
        if not new_rules and rules and not j.get('changed'):
            new_rules, changed = rules, False
        now = ts()
        chat = chat + [{'role': 'me', 'text': msg, 'at': now, 'by': uid},
                       {'role': 'ai', 'text': reply, 'at': now, 'changed': changed}]
        _save_state(conn, m['id'], new_rules, chat)
        return jsonify({'ok': True, 'reply': reply, 'rules': new_rules, 'changed': changed,
                        'chat': chat[-MAX_CHAT_KEEP:]})
    finally:
        conn.close()


@bp.route('/rules', methods=['POST', 'OPTIONS'])
@_ext_route
def screen_rules():
    """Manual edit of the saved rules (also used for 'clear')."""
    d = request.get_json(silent=True) or {}
    conn = get_db()
    try:
        m, err = _load_mandate(conn, d.get('mandate_id'))
        if err:
            return err
        problem = rules_problem(d.get('rules'))
        if problem:
            return _err(problem, 400)
        rules, chat, _a, _b = _get_state(conn, m['id'])
        new_rules = clean_rules(d.get('rules') or [])
        if d.get('clear_chat'):
            chat = []
        _save_state(conn, m['id'], new_rules, chat)
        return jsonify({'ok': True, 'rules': new_rules, 'chat': chat[-MAX_CHAT_KEEP:]})
    finally:
        conn.close()


# ══════════════════════════════════════════════════════════════════════════
#  DUPLICATES — which cards on a search page are already in the ATS
# ══════════════════════════════════════════════════════════════════════════
# Search cards carry no phone or e-mail, so a duplicate is recognised by:
#   exact   the card's Naukri profile reference equals one saved at push time
#   strong  same name AND the card names the candidate's company as a phrase
#   name    same name only — shown as "check", never treated as certain
_TITLES = re.compile(r'\b(mr|mrs|ms|miss|dr|er|eng|ca|cs)\.?\s+', re.I)


def norm_name(n):
    n = _TITLES.sub(' ', str(n or '').lower())
    n = re.sub(r'[^a-z ]+', ' ', n)
    return ' '.join(sorted(t for t in n.split() if len(t) > 1))


def _words(t):
    return set(w for w in re.findall(r'[a-z0-9&]+', str(t or '').lower()) if len(w) > 2)


_GENERIC = {'pvt', 'ltd', 'limited', 'private', 'india', 'the', 'and', 'company', 'services', 'solutions',
            'technologies', 'engineer', 'senior', 'manager', 'executive', 'assistant', 'junior', 'group'}


def mentions(card_text, phrase):
    """Does the card text carry this company / role (its distinctive words)?"""
    want = _words(phrase) - _GENERIC
    if not want:
        return False
    have = _words(card_text)
    return len(want & have) / len(want) >= 0.6


_CORP_TAIL = {'pvt', 'private', 'ltd', 'limited', 'llp', 'inc', 'co', 'corp', 'corporation', 'company', 'india', 'the'}


def _seq(t):
    return re.findall(r'[a-z0-9&]+', str(t or '').lower())


def company_in(card_text, company):
    """True only when the company's name appears as one phrase in the card
    ("Tata Power" — not "Tata Projects … Adani Power")."""
    want = _seq(company)
    while want and want[-1] in _CORP_TAIL:
        want.pop()
    while want and want[0] in _CORP_TAIL:
        want.pop(0)
    if not want or not any(len(w) >= 3 for w in want):
        return False
    have, n = _seq(card_text), len(want)
    return any(have[i:i + n] == want for i in range(len(have) - n + 1))


def names_compatible(a, b):
    """Two names could be the same person: they share a word ("R Mehta" / "Rahul Mehta")."""
    ta, tb = set(norm_name(a).split()), set(norm_name(b).split())
    return not ta or not tb or bool(ta & tb)


def match_level(card, cand):
    # exact  the same Naukri profile reference AND a compatible name
    #        (a reference that turns up on a different name is not trusted)
    if card.get('ref') and cand.get('naukri_ref') and card['ref'] == cand['naukri_ref'] \
            and names_compatible(card.get('name'), cand.get('name')):
        return 'exact'
    a, b = norm_name(card.get('name')), norm_name(cand.get('name'))
    if not a or not b:
        return None
    if a != b:
        # a middle name on one side only ("Rahul Kumar Sharma" / "Rahul Sharma"):
        # the same person only when 2+ words agree AND the card names their company
        ta, tb = set(a.split()), set(b.split())
        small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
        if len(small) >= 2 and small <= big and company_in(card.get('text') or '', cand.get('company')):
            return 'strong'
        return None
    # strong  same name AND the card names the candidate's company as a phrase.
    #         The role is NOT used: every card in a search shares the role words.
    if company_in(card.get('text') or '', cand.get('company')):
        return 'strong'
    return 'name'


def find_dupes(conn, m, cards):
    """[{key, best, others}] for the cards that are already in this agency's
    HireLab (the caller's access: a recruiter only sees their jobs + the pool)."""
    co = effective_company_id()
    try:
        from modules.access import allowed_mandate_ids, _pool_id
        allowed = allowed_mandate_ids(conn)
        pool_ok = _pool_id(conn)
    except ImportError:
        allowed, pool_ok = None, 0
    try:
        from modules.shared import central_mandate_id
        pool = int(central_mandate_id() or 0)
    except Exception:
        pool = 0
    mcache = {}

    def mand(mid):
        if mid not in mcache:
            r = conn.execute('SELECT id, role, client, status FROM mandates WHERE id=? AND owner_id=?', (mid, co)).fetchone()
            mcache[mid] = dict(r) if r else None
        return mcache[mid]

    has_ref = True
    out = []
    for c in cards:
        key = str(c.get('key') or '')[:80]
        card = {'name': str(c.get('name') or '')[:80], 'text': redact(c.get('text'))[:1200],
                'ref': str(c.get('ref') or '')[:120]}
        nn = norm_name(card['name'])
        if not key or (not nn and not card['ref']):
            continue
        rows = []
        if card['ref'] and has_ref:
            try:
                rows += conn.execute('SELECT id, name, company, designation, mandate_id, stage, naukri_ref FROM candidates '
                                     'WHERE owner_id=? AND naukri_ref=? LIMIT 20', (co, card['ref'])).fetchall()
            except Exception:
                has_ref = False
        # look up by the name's distinctive words (not only the first one, so a
        # middle name on one side does not hide the match)
        words = sorted((w for w in nn.split() if len(w) >= 3), key=len, reverse=True)[:3] or nn.split()[:1]
        if words:
            sel = 'SELECT id, name, company, designation, mandate_id, stage' + (', naukri_ref' if has_ref else '') + \
                  ' FROM candidates WHERE owner_id=? AND (' + ' OR '.join('LOWER(name) LIKE ?' for _ in words) + ') LIMIT 400'
            rows += conn.execute(sel, [co] + ['%' + w + '%' for w in words]).fetchall()
        hits, seen = [], set()
        for r in rows:
            r = dict(r)
            if r['id'] in seen:
                continue
            seen.add(r['id'])
            mid = int(r['mandate_id'] or 0)
            if allowed is not None and mid not in allowed and not (mid == pool_ok and mid):
                continue
            lvl = match_level(card, r)
            if not lvl:
                continue
            mm = mand(mid)
            if not mm:
                continue
            where = 'this_job' if mid == int(m['id']) else ('pool' if mid == pool else 'other_job')
            if lvl == 'name' and where != 'this_job':
                continue                                # same name elsewhere is just noise
            hits.append({'candidate_id': r['id'], 'mandate_id': mid, 'where': where, 'level': lvl,
                         'stage': r['stage'] or '', 'job': mm['role'] or '', 'client': mm['client'] or '',
                         'job_status': mm['status'] or '', 'name': r['name'] or ''})
        if not hits:
            continue
        rank = {'exact': 0, 'strong': 1, 'name': 2}
        wrank = {'this_job': 0, 'other_job': 1, 'pool': 2}
        hits.sort(key=lambda h: (wrank[h['where']], rank[h['level']]))
        out.append({'key': key, 'best': hits[0], 'others': hits[1:5]})
    return out


_WHERE_TXT = {'this_job': 'already in THIS job', 'other_job': 'already in another job', 'pool': 'already in the Central Database'}


def dupe_label(best):
    sure = best['level'] in ('exact', 'strong')
    txt = ('Already in HireLab' if sure else 'Maybe already in HireLab (same name)') + ': ' + _WHERE_TXT.get(best['where'], '')
    if best['where'] != 'pool' and best.get('job'):
        txt += ' \u2014 ' + best['job'] + (' (%s)' % best['client'] if best.get('client') else '')
    if best.get('stage'):
        txt += ' \u00b7 ' + best['stage']
    return txt


def mark_dupes(conn, m, profiles, results):
    """Put the duplicate check on each screening result, so the panel shows it
    even when the extension does not call /dupes (Search page tab)."""
    by_key = {str(p.get('key') or '')[:80]: p for p in profiles if isinstance(p, dict)}
    cards = []
    for k, p in by_key.items():
        txt = redact(p.get('text'))[:MAX_PROFILE_CHARS]
        name = str(p.get('name') or '').strip() or (txt.strip().split('\n')[0][:80] if txt.strip() else '')
        cards.append({'key': k, 'name': name, 'text': txt, 'ref': p.get('ref') or p.get('naukri_ref') or ''})
    found = {d['key']: d for d in find_dupes(conn, m, cards)}
    n = 0
    for r in results:
        d = found.get(r.get('key'))
        if not d:
            continue
        n += 1
        label = dupe_label(d['best'])
        r['dupe'] = dict(d['best'], label=label, others=d['others'])
        r['flags'] = ['\u26a0 ' + label] + [f for f in (r.get('flags') or []) if f]
        r['reason'] = '\u26a0 ' + label + '. ' + (r.get('reason') or '')
    return n


@bp.route('/dupes', methods=['POST', 'OPTIONS'])
@_ext_route
def screen_dupes():
    d = request.get_json(silent=True) or {}
    cards = d.get('cards') or []
    if not isinstance(cards, list) or not cards:
        return _err('No cards were read from the page.', 400)
    cards = [c for c in cards if isinstance(c, dict)][:60]
    conn = get_db()
    try:
        m, err = _load_mandate(conn, d.get('mandate_id'))
        if err:
            return err
        return jsonify({'ok': True, 'dupes': find_dupes(conn, m, cards), 'mandate_id': m['id']})
    finally:
        conn.close()
