"""
Job Breakdown + candidate explanation.

STEP A — Job Breakdown (one per mandate, saved)
  DeepSeek reads the mandate (JD, boolean, must/good skills, hiring intent,
  SOP, experience, CTC) and splits what the job needs into:
    core       deal-breakers: without these the person cannot do the job
    important  strongly preferred; a gap can be trained or offset
    nice       desirable; the job can be done without them
    limits     experience range, CTC ceiling, locations (mandate fields win)
    not_this   look-alike profiles to reject ("rooftop sales is not plant O&M")
  Each item carries "equivalents" (other names/tools that count the same).
  The recruiter sees it on the mandate's "Job Breakdown" tab and can edit it.
  It is regenerated automatically when the job text changes — unless the
  recruiter edited it, in which case it is kept and flagged "JD changed".

STEP B — Candidate explanation (Chrome extension, detailed profile page)
  POST /api/extension/explain compares one candidate with the breakdown:
  per core/important item: found in CV (with quote) / profile only / missing;
  nice-to-haves found; experience/CTC/location checks; risks; questions for
  the call; and a fit verdict. This call REPLACES the old intent-judge call
  (the extension asks score-match to skip it), so the blend below mirrors
  server.py's judge formula exactly, plus one new rule:
    any core requirement missing  ->  the score cannot reach "Strong Match".

The same breakdown also feeds the Naukri search Screener (naukri_screen.py).

Additive only: one new table. Nothing about a candidate is stored.
"""

import re
import json
import time
import hashlib
import threading
from functools import wraps
from flask import Blueprint, request, jsonify, session

from modules.shared import get_db, ts, effective_company_id, real_user_id, login_required, _core
from modules import register_migration

bp = Blueprint('job_profile', __name__)

LIMITS = {'core': 6, 'important': 8, 'nice': 10, 'not_this': 6, 'titles': 12, 'companies': 30}
PROFILE_VERSION = 2
EXPLAIN_LIMIT, WINDOW = 150, 600
_rl, _rl_lock = {}, threading.Lock()
_gen_locks, _gen_guard = {}, threading.Lock()


@register_migration
def _migrate_job_profile(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS mandate_job_profile (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL DEFAULT 0,
        mandate_id INTEGER NOT NULL,
        profile TEXT DEFAULT '{}',
        source_hash TEXT DEFAULT '',
        status TEXT DEFAULT 'ai',
        generated_at TEXT DEFAULT '',
        edited_by INTEGER DEFAULT 0,
        edited_at TEXT DEFAULT '',
        UNIQUE(company_id, mandate_id)
    )''')
    conn.commit()


# ══════════════════════════════════════════════════════════════════════════
#  PURE HELPERS (unit tested)
# ══════════════════════════════════════════════════════════════════════════
def _s(v, n):
    return re.sub(r'\s+', ' ', str(v or '')).strip()[:n]


def _num(v):
    try:
        f = float(v or 0)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def _items(raw, n, with_why=True):
    out, seen = [], set()
    for it in raw if isinstance(raw, list) else []:
        if isinstance(it, str):
            it = {'skill': it}
        if not isinstance(it, dict):
            continue
        skill = _s(it.get('skill') or it.get('name'), 90)
        if not skill or skill.lower() in seen:
            continue
        seen.add(skill.lower())
        eq = it.get('equivalents') or []
        if isinstance(eq, str):
            eq = [e for e in re.split(r'[,;/]', eq)]
        d = {'skill': skill,
             'equivalents': [x for x in (_s(e, 60) for e in eq) if x][:8]}
        if with_why:
            d['why'] = _s(it.get('why'), 220)
        out.append(d)
        if len(out) >= n:
            break
    return out


def _list(raw, n, width):
    if isinstance(raw, str):
        raw = re.split(r'[\n,;]+', raw)
    out, seen = [], set()
    for x in raw if isinstance(raw, list) else []:
        v = _s(x.get('name') if isinstance(x, dict) else x, width)
        if v and v.lower() not in seen:
            seen.add(v.lower())
            out.append(v)
        if len(out) >= n:
            break
    return out


def clean_companies(raw):
    """{'target': [...], 'ok': [...], 'avoid': [...]} — a company lives in
    one list only; avoid wins over target wins over ok."""
    raw = raw if isinstance(raw, dict) else {}
    out, seen = {}, set()
    for k in ('avoid', 'target', 'ok'):
        keep = []
        for c in _list(raw.get(k), LIMITS['companies'], 60):
            if c.lower() not in seen:
                seen.add(c.lower())
                keep.append(c)
        out[k] = keep
    return {'target': out['target'], 'ok': out['ok'], 'avoid': out['avoid']}


def clean_profile(p, mandate=None):
    """A well-formed breakdown. Mandate fields (experience, CTC) override the
    AI's limits, because the recruiter typed those numbers deliberately."""
    p = p if isinstance(p, dict) else {}
    lim = p.get('limits') if isinstance(p.get('limits'), dict) else {}
    locs = lim.get('locations') or []
    if isinstance(locs, str):
        locs = re.split(r'[,;/]', locs)
    out = {
        'summary': _s(p.get('summary'), 700),
        'core': _items(p.get('core'), LIMITS['core']),
        'important': _items(p.get('important'), LIMITS['important']),
        'nice': _items(p.get('nice'), LIMITS['nice'], with_why=False),
        'limits': {'exp_min': _num(lim.get('exp_min')), 'exp_max': _num(lim.get('exp_max')),
                   'ctc_max': _num(lim.get('ctc_max')),
                   'locations': [x for x in (_s(l, 60) for l in locs) if x][:8],
                   'notes': _s(lim.get('notes'), 300)},
        'not_this': [x for x in (_s(t, 180) for t in (p.get('not_this') or [])) if x][:LIMITS['not_this']],
        # v2 (Nov 2026): what a Naukri search CARD actually shows — employer
        # and designation — so the Screener can judge a card the way a
        # recruiter does.
        'companies': clean_companies(p.get('companies')),
        'titles': _list(p.get('titles'), LIMITS['titles'], 80),
        'v': PROFILE_VERSION,
    }
    # an item may live in one tier only — the stricter one wins
    seen = set()
    for tier in ('core', 'important', 'nice'):
        keep = []
        for it in out[tier]:
            if it['skill'].lower() not in seen:
                seen.add(it['skill'].lower())
                keep.append(it)
        out[tier] = keep
    if mandate is not None:
        def g(k):
            try:
                return mandate[k]
            except (IndexError, KeyError):
                return None
        if _num(g('exp_min')):
            out['limits']['exp_min'] = _num(g('exp_min'))
        if _num(g('exp_max')):
            out['limits']['exp_max'] = _num(g('exp_max'))
        if _num(g('ctc_max')):
            out['limits']['ctc_max'] = _num(g('ctc_max'))
        loc = _s(g('location'), 120)
        if loc and not out['limits']['locations']:
            out['limits']['locations'] = [x for x in (_s(l, 60) for l in re.split(r'[,;/]', loc)) if x][:8]
    return out


def profile_text(p):
    """The breakdown as compact text for other prompts (Screener, explain)."""
    if not p:
        return ''
    lines = []
    if p.get('summary'):
        lines.append('What the job really is: ' + p['summary'])

    def tier(name, items):
        if items:
            lines.append(name + ':')
            for it in items:
                eq = (' (also counts: ' + ', '.join(it['equivalents']) + ')') if it.get('equivalents') else ''
                lines.append('  - ' + it['skill'] + eq)
    tier('CORE (deal-breakers)', p.get('core'))
    tier('IMPORTANT (strongly preferred)', p.get('important'))
    tier('NICE-TO-HAVE (can do without)', p.get('nice'))
    lim = p.get('limits') or {}
    bits = []
    if lim.get('exp_min') or lim.get('exp_max'):
        bits.append('experience %s-%s yrs' % (('%g' % lim['exp_min']) if lim.get('exp_min') else '?',
                                              ('%g' % lim['exp_max']) if lim.get('exp_max') else '?'))
    if lim.get('ctc_max'):
        bits.append('CTC up to %g LPA' % lim['ctc_max'])
    if lim.get('locations'):
        bits.append('location ' + ', '.join(lim['locations']))
    if bits:
        lines.append('LIMITS: ' + '; '.join(bits) + (('. ' + lim['notes']) if lim.get('notes') else ''))
    if p.get('not_this'):
        lines.append('NOT THIS (reject look-alikes): ' + ' | '.join(p['not_this']))
    co = p.get('companies') or {}
    if co.get('target'):
        lines.append('TARGET COMPANIES (people here do this exact job): ' + ', '.join(co['target']))
    if co.get('ok'):
        lines.append('ACCEPTABLE COMPANIES: ' + ', '.join(co['ok']))
    if co.get('avoid'):
        lines.append('AVOID — do not source from: ' + ', '.join(co['avoid']))
    if p.get('titles'):
        lines.append('DESIGNATIONS THAT FIT: ' + ', '.join(p['titles']))
    return '\n'.join(lines)


def _tokens(t):
    return [w for w in re.findall(r'[a-z0-9&+#.]+', str(t or '').lower()) if len(w) > 1]


def quote_found(quote, text):
    """Is the AI's evidence quote really in this text? (60% of its words)"""
    q = _tokens(quote)
    if len(q) < 2:
        return False
    hay = set(_tokens(text))
    return sum(1 for w in q if w in hay) / len(q) >= 0.6


STATUSES = ('cv', 'profile', 'missing')
FITS = {'strong': 90, 'partial': 60, 'weak': 35, 'mismatch': 10}


def normalize_explanation(raw, prof, resume_text, profile_text_):
    raw = raw if isinstance(raw, dict) else {}
    by_id = {}
    for it in (raw.get('requirements') or raw.get('items') or []):
        if isinstance(it, dict) and it.get('id'):
            by_id[str(it['id']).strip().upper()] = it

    def rows(prefix, items):
        out = []
        for i, it in enumerate(items):
            r = by_id.get('%s%d' % (prefix, i + 1), {})
            st = str(r.get('status') or '').lower().strip()
            st = st if st in STATUSES else 'unknown'
            ev = _s(r.get('evidence'), 220)
            verified = None
            if st == 'cv':
                if ev and quote_found(ev, resume_text):
                    verified = True
                elif ev and quote_found(ev, profile_text_):
                    st, verified = 'profile', True       # it is real, but not in the CV
                else:
                    verified = False                      # AI said CV; the quote is not there
            elif st == 'profile' and ev:
                verified = quote_found(ev, profile_text_) or quote_found(ev, resume_text)
            out.append({'skill': it['skill'], 'status': st, 'evidence': ev, 'verified': verified})
        return out

    core = rows('C', prof.get('core') or [])
    imp = rows('I', prof.get('important') or [])
    nice_names = {n['skill'].lower(): n['skill'] for n in prof.get('nice') or []}
    nice_found = []
    for n in raw.get('nice_found') or []:
        k = _s(n, 90).lower()
        if k in nice_names and nice_names[k] not in nice_found:
            nice_found.append(nice_names[k])

    def check(key, ok_vals):
        c = (raw.get('checks') or {}).get(key) if isinstance(raw.get('checks'), dict) else None
        c = c if isinstance(c, dict) else {}
        st = str(c.get('status') or 'unknown').lower()
        return {'value': _s(c.get('value'), 60), 'status': st if st in ok_vals else 'unknown',
                'note': _s(c.get('note'), 160)}

    fit = str(raw.get('fit') or '').lower().strip()
    fit = fit if fit in FITS else 'partial'
    try:
        conf = max(0, min(100, int(raw.get('confidence', 70))))
    except (TypeError, ValueError):
        conf = 70
    return {
        'summary': _s(raw.get('summary'), 500),
        'core': core, 'important': imp, 'nice_found': nice_found,
        'checks': {'experience': check('experience', ('ok', 'low', 'high', 'unknown')),
                   'ctc': check('ctc', ('ok', 'over', 'unknown')),
                   'location': check('location', ('ok', 'relocation', 'unknown'))},
        'risks': [x for x in (_s(r, 200) for r in (raw.get('risks') or [])) if x][:3],
        'questions': [x for x in (_s(q, 200) for q in (raw.get('questions') or [])) if x][:3],
        'fit': fit, 'confidence': conf,
        'core_missing': [r['skill'] for r in core if r['status'] == 'missing'],
    }


def verdict_for(score):
    if score >= 75:
        return 'Strong Match', '#0F8A6B'
    if score >= 55:
        return 'Good Fit', '#2A73C5'
    if score >= 35:
        return 'Partial Match', '#D97706'
    return 'Not Suitable', '#A32D2D'


def base_from_request(d):
    """The match score (semantic + skills) the extension sent, or None when it
    is not available. None means "cannot be computed" — not zero — so blend()
    must fall back to the AI review alone rather than blend a 0 at 65% weight.
    None when: the extension says base_available is False; or base_score is
    missing, null, not a number, or <= 0."""
    if not isinstance(d, dict):
        return None
    if d.get('base_available') is False:
        return None
    if 'base_score' not in d or d.get('base_score') is None:
        return None
    try:
        f = float(d['base_score'])
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def blend(base, fit, conf, core_missing):
    """server.py's judge blend (65/35, confident mismatch capped at 34), plus:
    a missing core requirement caps the score below Strong Match (74).

    base=None means the match score could not be computed (semantic and skills
    both n/a). In that case the final is the AI review alone (100%), NOT
    base*0.65 with base treated as 0 — that would cap every such candidate at
    ~35 and wrongly mark them "Not Suitable". The caps below still apply."""
    b = FITS.get(fit, 60)
    judge = round(b * 0.7 + conf * 0.3 * (b / 90.0), 1)
    base_used = base is not None
    if base_used:
        final = round(float(base) * 0.65 + judge * 0.35, 1)
        formula = '65% match score + 35% AI review'
    else:
        final = judge
        formula = 'AI review only (match score not available)'
    caps = []
    if fit == 'mismatch' and conf >= 60 and final > 34.0:
        final = 34.0
        caps.append('AI judged this a mismatch for the role')
    if core_missing and final > 74.0:
        final = 74.0
        caps.append('Core requirement missing: ' + ', '.join(core_missing[:3]))
    v, c = verdict_for(final)
    return {'score': final, 'judge_score': judge, 'verdict': v, 'verdict_color': c,
            'caps': caps, 'base_used': base_used, 'formula': formula}


# ══════════════════════════════════════════════════════════════════════════
#  DeepSeek
# ══════════════════════════════════════════════════════════════════════════
GEN_PROMPT = """You are a senior agency recruiter for Solar, Electrical, Automation, Data Center and Renewable-energy roles in India.
Read the job below and write the breakdown a recruiter uses to SOURCE for it on Naukri. Remember what a Naukri search-result
card shows: current designation and employer, past employer, total experience, CTC, location, education and a few key skills.
So the most useful parts are WHO the person works for and WHAT their title is — not long skill lists.
Reply with ONLY a JSON object:
{"summary": "2-3 sentences: what this person will actually do day to day, at what level, in which product/industry",
 "titles": ["designations as candidates write them on Naukri that fit this job, e.g. 'Sr. Sales Engineer', 'Area Sales Manager'"],
 "companies": {"target": ["companies whose people do this exact job in this product line (the client's direct competitors and peers, plus any company named in the job text)"],
               "ok": ["adjacent companies whose people could make the switch"],
               "avoid": ["the client itself (an agency does not source from its own client) and any company the job text says to avoid"]},
 "core": [{"skill": "...", "why": "one line", "equivalents": ["other names/tools that count the same"]}],
 "important": [{"skill": "...", "why": "...", "equivalents": [...]}],
 "nice": [{"skill": "...", "equivalents": [...]}],
 "limits": {"locations": ["..."], "notes": "anything else that limits who fits (shift, travel, licence)"},
 "not_this": ["look-alike profiles that should be rejected, e.g. 'Rooftop solar sales is not utility-scale plant O&M', 'Panel builder sales is not OEM switchgear sales'"]}
Rules:
- core = without it the person cannot do this job from day one. 3-5 items, never more than 6. Write each as a capability a
  card or CV would show ("Utility-scale solar plant O&M", "LV switchgear channel sales"), not a single vague word.
- Must-have skills the recruiter entered are core unless obviously generic (e.g. MS Office). A long boolean is a SEARCH string,
  not a list of requirements: take only its central idea as core.
- important = strongly preferred; a gap can be trained or offset. nice = desirable; the job can be done without them.
- target companies: 5-15 real Indian or multinational companies active in India in this product line. Use your knowledge of
  the industry; the recruiter will correct the list. Do not list consultancies or job portals.
- titles: 4-10 designations at the right level; include common variants and abbreviations.
- If PEOPLE THE RECRUITER ALREADY LIKED are given, learn from them: their employers and titles are strong evidence for the
  target companies and titles.
- Do NOT invent hard requirements that are not in the job text. English only."""

EXPLAIN_PROMPT = """You are a senior recruiter checking ONE candidate against an agreed job breakdown.
For every requirement id (C1.. = core, I1.. = important) decide:
  "cv"      the RESUME clearly shows it (accept the listed equivalents)
  "profile" only the Naukri profile fields / skill list claim it
  "missing" not shown anywhere
and give "evidence": a short EXACT quote (max 20 words) copied from the resume or profile, or "" when missing.
Reply with ONLY a JSON object:
{"summary": "max 2 sentences, plain English, the decisive facts",
 "requirements": [{"id": "C1", "status": "cv|profile|missing", "evidence": "..."}],
 "nice_found": ["exact nice-to-have names that are shown"],
 "checks": {"experience": {"value": "e.g. 8 yrs", "status": "ok|low|high|unknown", "note": "..."},
            "ctc": {"value": "e.g. 12.5 LPA", "status": "ok|over|unknown", "note": "..."},
            "location": {"value": "...", "status": "ok|relocation|unknown", "note": "..."}},
 "fit": "strong|partial|weak|mismatch", "confidence": 0-100,
 "risks": ["up to 3 short risks"], "questions": ["up to 3 questions to ask on the screening call to close the gaps"]}
"mismatch" = the person is one of the NOT THIS look-alikes, or works in the wrong domain/function altogether.
Judge what the person actually DID (built, ran, maintained) — not just keywords. Never invent facts. English only."""


def _key(core):
    try:
        return (core.get_setting('deepseek_api_key') or '').strip()
    except Exception:
        return ''


def _parse(core, raw):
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
    return None


def _ask(core, key, system, user, max_tokens, endpoint, timeout):
    payload = {'model': 'deepseek-chat', 'temperature': 0, 'max_tokens': max_tokens,
               'response_format': {'type': 'json_object'},
               'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]}
    resp = core.call_deepseek(key, payload, timeout=timeout, endpoint=endpoint)
    if resp.status_code != 200:
        raise RuntimeError('DeepSeek returned HTTP %s' % resp.status_code)
    j = _parse(core, resp.json()['choices'][0]['message']['content'])
    if not isinstance(j, dict):
        raise ValueError('DeepSeek reply was not a JSON object')
    return j


# ══════════════════════════════════════════════════════════════════════════
#  Breakdown storage
# ══════════════════════════════════════════════════════════════════════════
def source_text(core, m):
    from modules.naukri_screen import job_brief
    return job_brief(core, m)


def has_job_content(core, m):
    def g(k):
        try:
            return str(m[k] or '').strip()
        except (IndexError, KeyError):
            return ''
    return any(g(k) not in ('', '[]') for k in ('jd', 'boolean_query', 'must_have_skills', 'search_intent'))


def _row(conn, mid):
    return conn.execute('SELECT * FROM mandate_job_profile WHERE company_id=? AND mandate_id=?',
                        (effective_company_id(), mid)).fetchone()


def _pack(r, cur_hash):
    try:
        p = json.loads(r['profile'] or '{}')
    except Exception:
        p = {}
    return {'profile': p, 'status': r['status'] or 'ai',
            'stale': bool(cur_hash and r['source_hash'] and r['source_hash'] != cur_hash),
            'generated_at': r['generated_at'] or '', 'edited_at': r['edited_at'] or ''}


def _save(conn, mid, prof, h, status):
    now = ts()
    conn.execute('''INSERT INTO mandate_job_profile (company_id, mandate_id, profile, source_hash, status,
                        generated_at, edited_by, edited_at) VALUES (?,?,?,?,?,?,?,?)
                    ON CONFLICT(company_id, mandate_id) DO UPDATE SET profile=excluded.profile,
                        source_hash=excluded.source_hash, status=excluded.status,
                        generated_at=CASE WHEN excluded.status='ai' THEN excluded.generated_at ELSE mandate_job_profile.generated_at END,
                        edited_by=excluded.edited_by, edited_at=excluded.edited_at''',
                 (effective_company_id(), mid, json.dumps(prof), h, status,
                  now if status == 'ai' else '', int(real_user_id() or 0) if status == 'edited' else 0,
                  now if status == 'edited' else ''))
    conn.commit()


_GOOD_STAGE = re.compile(r'shortlist|submit|cv sent|sent to client|interview|offer|select|placed|join|hired', re.I)


def liked_examples(conn, m, n=8):
    """Up to n short lines about people the recruiter moved forward on this
    job (pipeline stage) or marked 'open' in the Screener. '' when none.
    Only employer, title and experience — never contact details."""
    out = []
    try:
        rows = conn.execute('SELECT designation, company, experience, stage FROM candidates '
                            'WHERE owner_id=? AND mandate_id=? ORDER BY id DESC LIMIT 300',
                            (effective_company_id(), m['id'])).fetchall()
        for r in rows:
            if _GOOD_STAGE.search(str(r['stage'] or '')) and (r['designation'] or r['company']):
                out.append('- %s at %s, %s yrs (stage: %s)' % (_s(r['designation'], 60) or '?', _s(r['company'], 60) or '?',
                                                             ('%g' % r['experience']) if r['experience'] else '?', _s(r['stage'], 30)))
            if len(out) >= n:
                break
    except Exception as e:
        print('[job-profile] liked examples (pipeline) skipped: %s' % e)
    if len(out) < n:
        try:
            rows = conn.execute("SELECT card_text FROM screen_feedback WHERE company_id=? AND mandate_id=? "
                                "AND (my_verdict='open' OR downloaded=1) AND card_text<>'' ORDER BY id DESC LIMIT ?",
                                (effective_company_id(), m['id'], n - len(out))).fetchall()
            for r in rows:
                first = ' / '.join([l.strip() for l in str(r['card_text'] or '').split('\n') if l.strip()][:4])
                if first:
                    out.append('- Naukri card: ' + _s(first, 220))
        except Exception:
            pass        # feedback table not created yet
    return '\n'.join(out)


def _is_old_version(r):
    try:
        return int((json.loads(r['profile'] or '{}') or {}).get('v') or 1) < PROFILE_VERSION
    except Exception:
        return True


def generate(conn, core, m):
    key = _key(core)
    if not key:
        raise RuntimeError('DeepSeek is not set up. Add the DeepSeek API key in ATS Settings.')
    src = source_text(core, m)
    liked = liked_examples(conn, m)
    user = 'THE JOB:\n' + src + (('\n\nPEOPLE THE RECRUITER ALREADY LIKED FOR THIS JOB:\n' + liked) if liked else '')
    raw = _ask(core, key, GEN_PROMPT, user, 2400, 'job-breakdown', 75)
    prof = clean_profile(raw, m)
    if not prof['core'] and not prof['important']:
        raise ValueError('The AI returned an empty breakdown.')
    _save(conn, m['id'], prof, hashlib.sha1(src.encode('utf-8')).hexdigest(), 'ai')
    return prof


def ensure(conn, core, m, create=True):
    """The current breakdown for a mandate, regenerating an AI one whose job
    text changed. An edited breakdown is never overwritten automatically.
    Returns the packed dict, or None when there is nothing (and create=False
    or the mandate has no job content)."""
    h = hashlib.sha1(source_text(core, m).encode('utf-8')).hexdigest()
    r = _row(conn, m['id'])
    # An AI breakdown from before v2 (no companies / titles) is rebuilt once;
    # an edited one is kept — the recruiter adds companies in the editor.
    upgrade = bool(r) and r['status'] != 'edited' and _is_old_version(r) and create
    if r and not upgrade and (r['status'] == 'edited' or r['source_hash'] == h):
        return _pack(r, h)
    if not create or not has_job_content(core, m):
        return _pack(r, h) if r else None
    # one generation per mandate at a time; a second caller waits and reuses it
    lk_key = (effective_company_id(), m['id'])
    with _gen_guard:
        lk = _gen_locks.setdefault(lk_key, threading.Lock())
    with lk:
        r = _row(conn, m['id'])
        if r and (r['status'] == 'edited' or (r['source_hash'] == h and not _is_old_version(r))):
            return _pack(r, h)
        try:
            generate(conn, core, m)
        except Exception as exc:
            if r and r['source_hash'] == h:
                # only a v1 -> v2 upgrade failed: keep using the old breakdown
                print('[job-profile] v2 upgrade failed for mandate %s, keeping v1: %s' % (m['id'], exc))
                return _pack(r, h)
            raise
        return _pack(_row(conn, m['id']), h)


def load_for_prompt(conn, core, m):
    """Breakdown text for another prompt; '' when unavailable. Never raises."""
    try:
        got = ensure(conn, core, m, create=True)
        return profile_text(got['profile']) if got else ''
    except Exception as e:
        print('[job-profile] breakdown unavailable for mandate %s: %s' % (m['id'], e))
        return ''


# ══════════════════════════════════════════════════════════════════════════
#  Routes — ATS
# ══════════════════════════════════════════════════════════════════════════
def _mandate(conn, mid):
    m = conn.execute('SELECT * FROM mandates WHERE id=? AND owner_id=?', (mid, effective_company_id())).fetchone()
    if not m:
        return None
    try:
        from modules.access import can_see_mandate
        if not can_see_mandate(conn, mid):
            return None
    except ImportError:
        pass
    return m


def _err(msg, code):
    return jsonify({'ok': False, 'error': msg}), code


def _ai_err(exc):
    if type(exc).__name__ == 'TokenCapError':
        return _err('Your AI usage cap for this period is reached. Ask the admin to raise it.', 429)
    print('[job-profile] AI failed: %s: %s' % (type(exc).__name__, exc))
    msg = str(exc) if 'DeepSeek is not set up' in str(exc) else \
        'The AI could not build the breakdown right now (%s). Try again.' % type(exc).__name__
    return _err(msg, 502)


@bp.route('/api/job-profile/<int:mid>', methods=['GET'])
@login_required
def get_profile(mid):
    core = _core()
    conn = get_db()
    try:
        m = _mandate(conn, mid)
        if not m:
            return _err('Not found', 404)
        content = has_job_content(core, m)
        try:
            got = ensure(conn, core, m, create=request.args.get('ensure') == '1' and content)
        except Exception as exc:
            return _ai_err(exc)
        return jsonify({'ok': True, 'limit_warnings': _limit_warnings(conn, m, (got or {}).get('profile')), 'has_job_content': content, 'ai_available': bool(_key(core)),
                        **(got or {'profile': None, 'status': 'none', 'stale': False,
                                   'generated_at': '', 'edited_at': ''})})
    finally:
        conn.close()


@bp.route('/api/job-profile/<int:mid>/generate', methods=['POST'])
@login_required
def regen_profile(mid):
    core = _core()
    conn = get_db()
    try:
        m = _mandate(conn, mid)
        if not m:
            return _err('Not found', 404)
        if not has_job_content(core, m):
            return _err('Add a JD, boolean or must-have skills to this mandate first.', 400)
        try:
            prof = generate(conn, core, m)
        except Exception as exc:
            return _ai_err(exc)
        h = hashlib.sha1(source_text(core, m).encode('utf-8')).hexdigest()
        return jsonify({'ok': True, 'limit_warnings': _limit_warnings(conn, m, prof), **_pack(_row(conn, mid), h), 'profile': prof})
    finally:
        conn.close()


@bp.route('/api/job-profile/<int:mid>', methods=['PUT', 'POST'])
@login_required
def save_profile(mid):
    core = _core()
    d = request.get_json(silent=True) or {}
    conn = get_db()
    try:
        m = _mandate(conn, mid)
        if not m:
            return _err('Not found', 404)
        prof = clean_profile(d.get('profile'), m)
        if not prof['core'] and not prof['important'] and not prof['nice']:
            return _err('The breakdown needs at least one requirement.', 400)
        h = hashlib.sha1(source_text(core, m).encode('utf-8')).hexdigest()
        _save(conn, mid, prof, h, 'edited')
        return jsonify({'ok': True, 'limit_warnings': _limit_warnings(conn, m, prof), **_pack(_row(conn, mid), h)})
    finally:
        conn.close()


def _limit_warnings(conn, m, prof):
    """Companies of the breakdown that break a client limit. Company admins only; never stops the page."""
    try:
        from modules.ma_limits import breakdown_warnings
        from modules.shared import is_company_admin
        return breakdown_warnings(conn, m['owner_id'], m['client'], (prof or {}).get('companies')) if is_company_admin() else []
    except Exception as e:
        print('[job-profile] client limits not shown: %s: %s' % (type(e).__name__, e))
        return []


# ══════════════════════════════════════════════════════════════════════════
#  Route — Chrome extension explanation
# ══════════════════════════════════════════════════════════════════════════
def _rate_ok(uid):
    now = time.time()
    with _rl_lock:
        q = [t for t in _rl.get(uid, []) if now - t < WINDOW]
        if len(q) >= EXPLAIN_LIMIT:
            _rl[uid] = q
            return False
        q.append(now)
        _rl[uid] = q
        return True



def _req_lines(prof):
    out = []
    for i, it in enumerate(prof.get('core') or []):
        out.append('C%d (core): %s%s' % (i + 1, it['skill'],
                   (' [equivalents: ' + ', '.join(it['equivalents']) + ']') if it.get('equivalents') else ''))
    for i, it in enumerate(prof.get('important') or []):
        out.append('I%d (important): %s%s' % (i + 1, it['skill'],
                   (' [equivalents: ' + ', '.join(it['equivalents']) + ']') if it.get('equivalents') else ''))
    return out


def job_rules(conn, mid):
    """The recruiter's saved rules for this job (shared with the Screener)."""
    try:
        from modules.naukri_screen import _get_state
        return _get_state(conn, mid)[0]
    except Exception:
        return []


def job_context(conn, m, prof):
    nice = ', '.join(n['skill'] for n in prof.get('nice') or []) or '(none)'
    try:
        intent = str(m['search_intent'] or '').strip()
    except (IndexError, KeyError):
        intent = ''
    rules = job_rules(conn, m['id'])
    return ('JOB: %s at %s\n%s\n\nREQUIREMENT IDS:\n%s\nNICE-TO-HAVE: %s\n%s%s' % (
        m['role'], m['client'], profile_text(prof), '\n'.join(_req_lines(prof)), nice,
        ('HIRING INTENT: ' + intent[:1500] + '\n') if intent else '',
        ('RECRUITER\'S RULES FOR THIS JOB (they override your general judgement):\n' +
         '\n'.join('- ' + r for r in rules) + '\n') if rules else ''))


def candidate_block(resume, prof_txt):
    return 'CANDIDATE\n%sNAUKRI PROFILE:\n%s' % (
        ('RESUME:\n' + resume[:5500] + '\n\n') if resume else '(no resume text available)\n\n', prof_txt[:3500])


@bp.route('/api/extension/explain', methods=['POST', 'OPTIONS'])
def explain():
    if request.method == 'OPTIONS':
        return ('', 204)
    if not session.get('user_id'):
        return jsonify({'ok': False, 'error': 'auth_required',
                        'message': 'Please log into HireLab in this browser first.'}), 401
    try:
        return _explain()
    except Exception as exc:
        import traceback
        traceback.print_exc()
        return _err('Explanation failed on the server: %s: %s' % (type(exc).__name__, exc), 500)


def _explain():
    core = _core()
    d = request.get_json(silent=True) or {}
    try:
        mid = int(d.get('mandate_id'))
    except (TypeError, ValueError):
        return _err('Pick a mandate first.', 400)
    # Phone numbers and e-mails never go to the AI (same rule as the Screener).
    from modules.naukri_screen import redact
    resume = redact(d.get('resume_text'))
    prof_txt = redact(d.get('candidate_text'))
    if len(resume) + len(prof_txt) < 30:
        return _err('No candidate text was read from the page.', 400)
    conn = get_db()
    try:
        m = _mandate(conn, mid)
        if not m:
            return _err('Mandate not found, or it is not yours.', 404)
        key = _key(core)
        if not key:
            return jsonify({'ok': False, 'kind': 'nokey',
                            'error': 'DeepSeek is not set up in ATS Settings, so there is no AI review.'})
        if not has_job_content(core, m):
            return jsonify({'ok': False, 'kind': 'nojd',
                            'error': 'This mandate has no JD, boolean or must-have skills, so there is nothing to explain against.'})
        if not _rate_ok(int(real_user_id() or 0)):
            return _err('Too many AI reviews in the last 10 minutes. Wait a little.', 429)
        try:
            got = ensure(conn, core, m, create=True)
        except Exception as exc:
            return _ai_err(exc)
        prof = (got or {}).get('profile') or {}

        user = job_context(conn, m, prof) + '\n\n---\n' + candidate_block(resume, prof_txt)
        try:
            raw = _ask(core, key, EXPLAIN_PROMPT, user, 1500, 'profile-explain', 45)
        except Exception as exc:
            return _ai_err(exc)
        ex = normalize_explanation(raw, prof, resume, prof_txt)
        out = {'ok': True, 'explanation': ex,
               'breakdown': prof, 'breakdown_status': got.get('status'), 'breakdown_stale': got.get('stale'),
               'mandate_id': mid}
        if 'base_score' in d or 'base_available' in d:
            out['final'] = blend(base_from_request(d), ex['fit'], ex['confidence'], ex['core_missing'])
        return jsonify(out)
    finally:
        conn.close()


# ══════════════════════════════════════════════════════════════════════════
#  Discuss the review — the recruiter challenges a point, quoting the CV
# ══════════════════════════════════════════════════════════════════════════
CHAT_PROMPT = """You reviewed ONE candidate against the agreed job breakdown (below, with your current review).
The recruiter now challenges or asks about a point, often quoting lines they selected on the profile page.
Re-read the candidate text yourself before answering.
- If the recruiter is right, correct your review. If they are wrong, say so politely and show the evidence.
  Never agree just to please; never invent facts.
- "reply": in the recruiter's own language style (Hinglish if they wrote Hinglish), max 80 words.
Reply with ONLY a JSON object:
{"reply": "...", "agree": true|false,
 "updates": [{"id": "C2", "status": "cv|profile|missing", "evidence": "EXACT quote, max 20 words, from the resume or profile"}],
 "fit": "strong|partial|weak|mismatch", "confidence": 0-100,
 "summary": "updated 2-sentence summary, or \"\" if unchanged",
 "rule": "a short GENERAL rule for this job that should apply to every candidate, or \"\""}
"updates" lists only requirements whose verdict changes. Give a "rule" only when the recruiter corrected HOW a
requirement should be judged in general (e.g. "Count substation commissioning as HT switchyard experience"),
never for a fact about this one person."""


def _raw_from_client(ex, prof):
    """The review the panel is showing, back in the model's id format."""
    reqs = []
    for tier, pre in (('core', 'C'), ('important', 'I')):
        shown = {str(r.get('skill', '')).lower(): r for r in (ex.get(tier) or []) if isinstance(r, dict)}
        for i, it in enumerate(prof.get(tier) or []):
            r = shown.get(it['skill'].lower()) or {}
            reqs.append({'id': '%s%d' % (pre, i + 1), 'status': r.get('status') or 'unknown',
                         'evidence': r.get('evidence') or ''})
    return {'summary': ex.get('summary') or '', 'requirements': reqs,
            'nice_found': ex.get('nice_found') or [], 'checks': ex.get('checks') or {},
            'fit': ex.get('fit') or 'partial', 'confidence': ex.get('confidence', 70),
            'risks': ex.get('risks') or [], 'questions': ex.get('questions') or []}


def _is_freelancer():
    try:
        u = get_db()
        try:
            r = u.execute('SELECT role FROM users WHERE id=?', (int(real_user_id() or 0),)).fetchone()
        finally:
            u.close()
        return bool(r and r['role'] == 'freelancer_sourcer')
    except Exception:
        return False


@bp.route('/api/extension/explain/chat', methods=['POST', 'OPTIONS'])
def explain_chat():
    if request.method == 'OPTIONS':
        return ('', 204)
    if not session.get('user_id'):
        return jsonify({'ok': False, 'error': 'auth_required',
                        'message': 'Please log into HireLab in this browser first.'}), 401
    try:
        return _explain_chat()
    except Exception as exc:
        import traceback
        traceback.print_exc()
        return _err('Chat failed on the server: %s: %s' % (type(exc).__name__, exc), 500)


def _explain_chat():
    core = _core()
    d = request.get_json(silent=True) or {}
    from modules.naukri_screen import redact
    msg = str(d.get('message') or '').strip()[:1500]
    quotes = [redact(q)[:700] for q in (d.get('quotes') or []) if str(q or '').strip()][:3]
    if not msg and not quotes:
        return _err('Type your point first.', 400)
    try:
        mid = int(d.get('mandate_id'))
    except (TypeError, ValueError):
        return _err('Pick a mandate first.', 400)
    resume = redact(d.get('resume_text'))
    prof_txt = redact(d.get('candidate_text'))
    ex_in = d.get('explanation') if isinstance(d.get('explanation'), dict) else {}
    conn = get_db()
    try:
        m = _mandate(conn, mid)
        if not m:
            return _err('Mandate not found, or it is not yours.', 404)
        key = _key(core)
        if not key:
            return _err('DeepSeek is not set up in ATS Settings.', 400)
        if not _rate_ok(int(real_user_id() or 0)):
            return _err('Too many AI messages in the last 10 minutes. Wait a little.', 429)
        got = ensure(conn, core, m, create=False)
        prof = (got or {}).get('profile') or {}
        if not prof:
            return _err('This job has no breakdown yet. Re-score the profile first.', 400)
        cur = _raw_from_client(ex_in, prof)
        review = '\n'.join('%s: %s%s' % (r['id'], r['status'], (' — "' + r['evidence'] + '"') if r['evidence'] else '')
                           for r in cur['requirements'])
        hist = []
        for h in (d.get('history') or [])[-8:]:
            if isinstance(h, dict) and h.get('text'):
                hist.append(('Recruiter: ' if h.get('role') == 'me' else 'You: ') + redact(h['text'])[:500])
        user = (job_context(conn, m, prof) + '\n\nYOUR CURRENT REVIEW:\n' + review +
                '\nfit: %s (confidence %s)\nsummary: %s\n\n---\n' % (cur['fit'], cur['confidence'], cur['summary']) +
                candidate_block(resume, prof_txt) +
                ('\n\n---\nCONVERSATION SO FAR:\n' + '\n'.join(hist) if hist else '') +
                ('\n\nTHE RECRUITER QUOTES FROM THE PAGE:\n' + '\n'.join('> ' + q for q in quotes) if quotes else '') +
                '\n\nRECRUITER: ' + (msg or '(see the quote)'))
        try:
            raw = _ask(core, key, CHAT_PROMPT, user, 900, 'profile-explain-chat', 45)
        except Exception as exc:
            return _ai_err(exc)

        merged = dict(cur)
        merged['requirements'] = [dict(r) for r in cur['requirements']]
        changed = []
        by_id = {r['id']: r for r in merged['requirements']}
        for u in raw.get('updates') or []:
            if not isinstance(u, dict):
                continue
            rid = str(u.get('id') or '').strip().upper()
            if rid in by_id and str(u.get('status') or '').lower() in STATUSES:
                by_id[rid]['status'] = str(u['status']).lower()
                by_id[rid]['evidence'] = str(u.get('evidence') or '')
                changed.append(rid)
        if str(raw.get('fit') or '').lower() in FITS:
            merged['fit'] = str(raw['fit']).lower()
        try:
            merged['confidence'] = int(raw.get('confidence', merged['confidence']))
        except (TypeError, ValueError):
            pass
        if str(raw.get('summary') or '').strip():
            merged['summary'] = raw['summary']
        ex = normalize_explanation(merged, prof, resume, prof_txt)
        out = {'ok': True, 'reply': _s(raw.get('reply'), 700) or 'OK.', 'agree': bool(raw.get('agree')),
               'changed': changed, 'explanation': ex, 'rule_added': '', 'rules': None}
        if 'base_score' in d or 'base_available' in d:
            out['final'] = blend(base_from_request(d), ex['fit'], ex['confidence'], ex['core_missing'])
        rule = _s(raw.get('rule'), 2000)
        if rule and out['agree'] and not _is_freelancer():
            try:
                from modules.naukri_screen import _get_state, _save_state, clean_rules, rules_problem
                rules, chat, _a, _b = _get_state(conn, mid)
                problem = rules_problem(rules + [rule])
                if problem:                     # say it, never drop the rule silently
                    out['reply'] += ' ' + problem
                new = rules if problem else clean_rules(rules + [rule])
                if len(new) > len(rules):
                    _save_state(conn, mid, new, chat, 'candidate chat')
                    out['rule_added'] = rule
                out['rules'] = new
            except Exception as e:
                print('[job-profile] rule save failed: %s' % e)
        return jsonify(out)
    finally:
        conn.close()
