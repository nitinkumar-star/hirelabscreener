"""
Matching Candidates — the score behind the tab (Dec 2026)

Before this, the tab ranked people by ONE number: cosine similarity between a
candidate's vector and the JD vector. That number says "this profile reads like
this JD", not "this person fits this job", so the tab showed people far outside
the experience band, over budget, in the wrong city, or carrying the very words
the boolean string excluded.

Now the vector only RETRIEVES (the closest few hundred people). The ranking is
one score built from parts the recruiter can read:

    role     (40)  how far above the database average this profile sits for
                   this JD (vector z-score), +10 when the designation is one of
                   the job's fitting titles
    skills   (25)  share of the job's CORE items (job breakdown, else must-have
                   skills, plus every AND-group of the boolean) found in the
                   profile or resume text, synonyms included
    exp      (15)  experience against the job's band
    ctc      (10)  current CTC against the budget
    location (10)  current / preferred city against the job's cities

A part that cannot be judged (no limit on the job, or the candidate's field is
empty) is left out of the weighting instead of being guessed, and shown as "?".

Hard misses mark the person OUT OF RANGE (hidden by default, never deleted):
experience far outside the band, CTC more than 10% over budget, current
company on the avoid list, an excluded boolean term in the current role or
skills, or a rejection by this same client before.

Pure functions only (no database, no Flask), unit tested in test_match_rank.py.
"""

import math
import re

WEIGHTS = {'role': 40, 'skills': 25, 'exp': 15, 'ctc': 10, 'location': 10}
OUT_CAP = 44          # an out-of-range person never scores above this
AI_WEIGHT = 0.6       # once the AI has checked a person, its score carries 60%

_ANY_LOC = {'anywhere', 'any', 'pan india', 'all india', 'india', 'remote', 'any location', 'open to relocate',
            'willing to relocate', 'relocate', 'flexible'}
# one name per city, so "Bengaluru" matches "Bangalore" and NCR covers its cities
_CITY = {
    'bengaluru': 'bangalore', 'blr': 'bangalore',
    'gurugram': 'gurgaon', 'ggn': 'gurgaon',
    'bombay': 'mumbai', 'navi mumbai': 'mumbai', 'thane': 'mumbai',
    'madras': 'chennai', 'calcutta': 'kolkata', 'poona': 'pune', 'pimpri': 'pune', 'chinchwad': 'pune',
    'baroda': 'vadodara', 'trivandrum': 'thiruvananthapuram', 'cochin': 'kochi', 'vizag': 'visakhapatnam',
    'secunderabad': 'hyderabad', 'new delhi': 'delhi', 'greater noida': 'noida',
}
_NCR = {'delhi', 'noida', 'gurgaon', 'faridabad', 'ghaziabad', 'ncr', 'delhi ncr'}


# ── text helpers ─────────────────────────────────────────────────────────
def tokens(text):
    return re.findall(r'[a-z0-9&+#]+', str(text or '').lower())


class Haystack:
    """A candidate's text, tokenised once, for fast whole-phrase lookups."""

    def __init__(self, text):
        self.s = ' ' + ' '.join(tokens(text)) + ' '

    def has(self, phrase):
        want = tokens(phrase)
        if not want:
            return False
        return (' ' + ' '.join(want) + ' ') in self.s


def _num(v):
    try:
        f = float(v or 0)
        return f if f > 0 and math.isfinite(f) else 0.0
    except (TypeError, ValueError):
        return 0.0


def _list(v):
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x or '').strip()]
    s = str(v or '').strip()
    if not s:
        return []
    if s.startswith('['):
        try:
            import json
            j = json.loads(s)
            if isinstance(j, list):
                return [str(x).strip() for x in j if str(x or '').strip()]
        except Exception:
            pass
    return [x.strip() for x in re.split(r'[,;\n]', s) if x.strip()]


def city(name):
    n = ' '.join(tokens(name))
    return _CITY.get(n, n)


def split_places(text):
    return [p for p in (x.strip() for x in re.split(r'[,;/|]|\band\b|\bor\b', str(text or ''), flags=re.I)) if p]


# ── the job, read once per request ───────────────────────────────────────
def job_spec(m, breakdown=None, bool_groups=None, bool_excluded=None, must_have=None):
    """Everything the scorer needs about one job.
    m: mandate row/dict. breakdown: the job breakdown (modules/job_profile) or None.
    bool_groups / bool_excluded: from the boolean string. must_have: mandate must-have skills."""
    def g(k):
        try:
            return m[k]
        except (IndexError, KeyError, TypeError):
            return None
    bd = breakdown if isinstance(breakdown, dict) else {}
    lim = bd.get('limits') if isinstance(bd.get('limits'), dict) else {}
    exp_min = _num(g('exp_min')) or _num(lim.get('exp_min'))
    exp_max = _num(g('exp_max')) or _num(lim.get('exp_max'))
    ctc_max = _num(g('ctc_max')) or _num(lim.get('ctc_max'))
    locs = split_places(g('location')) or [str(x) for x in (lim.get('locations') or []) if str(x).strip()]
    any_loc = not locs or any(' '.join(tokens(l)) in _ANY_LOC for l in locs)

    # CORE items: each is a list of phrases, any one of which satisfies it
    items = []
    for it in (bd.get('core') or []):
        if isinstance(it, dict) and str(it.get('skill') or '').strip():
            items.append({'label': str(it['skill']).strip(),
                          'any': [str(it['skill']).strip()] + [str(e).strip() for e in (it.get('equivalents') or []) if str(e).strip()]})
    if not items:
        for s in _list(must_have):
            items.append({'label': s, 'any': [s]})
    seen = {i['label'].lower() for i in items}
    for grp in (bool_groups or []):
        grp = [str(t).strip() for t in grp if str(t).strip()]
        if not grp:
            continue
        label = ' / '.join(grp[:3]) + (' …' if len(grp) > 3 else '')
        if label.lower() in seen or any(t.lower() in seen for t in grp):
            continue
        seen.add(label.lower())
        items.append({'label': label, 'any': grp})
    companies = bd.get('companies') if isinstance(bd.get('companies'), dict) else {}
    return {
        'exp_min': exp_min, 'exp_max': exp_max, 'ctc_max': ctc_max,
        'locations': [] if any_loc else locs, 'cities': set() if any_loc else {city(l) for l in locs},
        'items': items[:15],
        'excluded': [str(x).strip() for x in (bool_excluded or []) if str(x).strip()],
        'titles': [str(x).strip() for x in (bd.get('titles') or []) if str(x).strip()],
        'target': [str(x).strip() for x in (companies.get('target') or []) if str(x).strip()],
        'avoid': [str(x).strip() for x in (companies.get('avoid') or []) if str(x).strip()],
        'client': str(g('client') or '').strip(),
    }


# ── vector calibration ───────────────────────────────────────────────────
def calibrate(sims):
    """(mean, std) of all similarity scores for this JD across the database."""
    vals = [float(s) for s in sims]
    if not vals:
        return 0.0, 0.0
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / len(vals)
    return mean, math.sqrt(var)


def role_part(sim, mean, std):
    """0-100: 50 = database average for this JD, ~85 = top 1%, 100 = far above everyone."""
    if std <= 1e-9:
        return 50
    z = (float(sim) - mean) / std
    return int(round(max(0.0, min(100.0, 50 + 15 * z))))


# ── one candidate ────────────────────────────────────────────────────────
def _exp_part(exp, spec):
    lo, hi = spec['exp_min'], spec['exp_max']
    if not (lo or hi):
        return None, ''
    if exp is None:
        return None, 'experience not known'
    lo2, hi2 = lo or 0, hi or 99
    if lo2 <= exp <= hi2:
        return 100, ''
    if lo2 - 1 <= exp <= hi2 + 2:
        return 60, 'exp low' if exp < lo2 else 'exp high'
    return 0, 'exp far below' if exp < lo2 else 'exp far above'


def _ctc_part(ctc, expected, spec):
    cmax = spec['ctc_max']
    if not cmax:
        return None, ''
    if not ctc:
        if expected and expected > cmax * 1.25:
            return None, 'expects %g LPA' % expected
        return None, 'CTC not known'
    if ctc <= cmax:
        if expected and expected > cmax * 1.25:
            return 70, 'expects %g LPA' % expected
        return 100, ''
    if ctc <= cmax * 1.1:
        return 60, 'CTC slightly above budget'
    return 0, 'over budget (%g LPA)' % ctc


def _loc_part(loc, pref, spec):
    if not spec['cities']:
        return None, ''
    have = split_places(loc) + split_places(pref)
    if not have:
        return None, 'location not known'
    norm = {city(h) for h in have}
    if any(' '.join(tokens(h)) in _ANY_LOC for h in have):
        return 100, ''
    if norm & spec['cities']:
        return 100, ''
    if (norm & _NCR) and (spec['cities'] & _NCR):
        return 100, ''
    return 30, 'relocation'


def score(c, spec, sim, mean, std, text=''):
    """The full scored row for one candidate.
    c: dict with designation, company, experience, ctc_current, ctc_expected, location,
       preferred_location, key_skills, ... ; text: everything else we know (resume / embedding text)."""
    def g(k):
        try:
            v = c[k]
        except (IndexError, KeyError, TypeError):
            return None
        return v
    designation, company = str(g('designation') or ''), str(g('company') or '')
    current = Haystack(' '.join([designation, company, ' '.join(_list(g('key_skills'))),
                                 ' '.join(_list(g('key_skill_tags')))]))
    whole = Haystack(' '.join([designation, company, str(g('career_summary') or ''),
                               ' '.join(_list(g('key_skills'))), ' '.join(_list(g('secondary_skills'))),
                               ' '.join(_list(g('key_skill_tags'))), ' '.join(_list(g('domain_tags'))),
                               ' '.join(_list(g('product_handles'))), ' '.join(_list(g('function_tags'))),
                               str(text or '')]))
    flags, hard = [], []
    parts = {}

    # role (vector, calibrated) + fitting title
    role = role_part(sim, mean, std)
    title_hit = next((t for t in spec['titles'] if Haystack(designation).has(t)), '')
    if title_hit:
        role = min(100, role + 10)
    parts['role'] = role

    # skills
    if spec['items']:
        hit, missing = 0, []
        for it in spec['items']:
            if any(whole.has(p) for p in it['any']):
                hit += 1
            else:
                missing.append(it['label'])
        parts['skills'] = int(round(100.0 * hit / len(spec['items'])))
        skills = {'hit': hit, 'total': len(spec['items']), 'missing': missing[:6]}
    else:
        parts['skills'] = None
        skills = None

    exp = _num(g('experience')) or None
    parts['exp'], n = _exp_part(exp, spec)
    if n:
        flags.append(n)
    if parts['exp'] == 0:
        hard.append('Experience %g yrs is far outside %s-%s yrs' % (
            exp, ('%g' % spec['exp_min']) if spec['exp_min'] else '0', ('%g' % spec['exp_max']) if spec['exp_max'] else '∞'))

    ctc, expected = _num(g('ctc_current')) or None, _num(g('ctc_expected')) or None
    parts['ctc'], n = _ctc_part(ctc, expected, spec)
    if n:
        flags.append(n)
    if parts['ctc'] == 0:
        hard.append('Current CTC %g LPA is over the %g LPA budget' % (ctc, spec['ctc_max']))

    parts['location'], n = _loc_part(g('location'), g('preferred_location'), spec)
    if n:
        flags.append(n)

    # companies
    cur_co = Haystack(company)
    if any(cur_co.has(a) for a in spec['avoid']):
        hard.append('Current company %s is on the avoid list' % company)
    target = any(cur_co.has(t) for t in spec['target'])
    if target:
        flags.insert(0, 'target co.')
    if spec['client'] and cur_co.has(spec['client']):
        flags.append('works at the client')

    # excluded boolean terms: only the CURRENT role / skills count; an old job
    # mentioned deep in the resume is a flag, not a miss
    for term in spec['excluded']:
        if current.has(term):
            hard.append('Has "%s", which this job excludes' % term)
            break
        if whole.has(term):
            flags.append('mentions %s' % term)
            break

    # weighted total over the parts that could be judged
    tot = wsum = 0.0
    for k, w in WEIGHTS.items():
        if parts.get(k) is not None:
            tot += parts[k] * w
            wsum += w
    final = tot / wsum if wsum else 0.0
    if target:
        final += 5
    final = max(0.0, min(100.0, final))
    if hard:
        final = min(final, OUT_CAP)
    seen, fl = set(), []
    for f in flags:
        if f.lower() not in seen:
            seen.add(f.lower())
            fl.append(f)
    return {'score': round(final, 1), 'rule_score': round(final, 1), 'parts': parts, 'skills': skills,
            'flags': fl[:5], 'out_of_range': bool(hard), 'why_out': hard[:3], 'title_fit': title_hit}


def apply_ai(row, ai):
    """Blend a stored AI check into a scored row (in place)."""
    if not ai or ai.get('verdict') not in ('open', 'maybe', 'skip') or ai.get('score') is None:
        return row
    row['ai'] = ai
    final = (1 - AI_WEIGHT) * row['rule_score'] + AI_WEIGHT * float(ai['score'])
    if ai['verdict'] == 'skip' or row['out_of_range']:
        final = min(final, OUT_CAP)
    row['score'] = round(max(0.0, min(100.0, final)), 1)
    return row


def penalise(row, points, flag):
    row['score'] = round(max(0.0, row['score'] - points), 1)
    row['rule_score'] = round(max(0.0, row['rule_score'] - points), 1)
    if flag and flag not in row['flags']:
        row['flags'].append(flag)
    return row


def mark_out(row, why):
    row['out_of_range'] = True
    row['why_out'] = (row.get('why_out') or []) + [why]
    row['score'] = min(row['score'], OUT_CAP)
    row['rule_score'] = min(row['rule_score'], OUT_CAP)
    return row


# ── the card the AI reads (same rubric as the Naukri Screener) ────────────
def card_text(c, history=None, resume=''):
    """A short card for one ATS candidate, shaped like a Naukri result card so
    the Naukri Screener's prompt and code-read facts work unchanged."""
    def g(k):
        try:
            v = c[k]
        except (IndexError, KeyError, TypeError):
            return ''
        return '' if v is None else v
    lines = []
    d, co = str(g('designation')).strip(), str(g('company')).strip()
    if d or co:
        lines.append('Current: %s%s' % (d, (' at ' + co) if co else ''))
    for h in (history or [])[:4]:
        lines.append('Previous: %s' % h)
    bits = []
    if _num(g('experience')):
        bits.append('%g years' % _num(g('experience')))
    if _num(g('ctc_current')):
        bits.append('%g LPA' % _num(g('ctc_current')))
    if _num(g('ctc_expected')):
        bits.append('expects %g LPA' % _num(g('ctc_expected')))
    if str(g('notice_period')).strip() not in ('', '0', '0.0', 'None'):
        bits.append('notice %s days' % g('notice_period'))
    loc = str(g('location')).strip()
    if loc:
        bits.append(loc)
    if str(g('preferred_location')).strip():
        bits.append('prefers ' + str(g('preferred_location')).strip())
    if bits:
        lines.append(' | '.join(bits))
    if str(g('qualification')).strip():
        lines.append('Education: ' + str(g('qualification')).strip())
    sk = _list(g('key_skills')) + [s for s in _list(g('key_skill_tags')) if s not in _list(g('key_skills'))]
    if sk:
        lines.append('Key skills: ' + ', '.join(sk[:14]))
    for lab, k in (('Domain', 'domain_tags'), ('Products', 'product_handles'), ('Industry', 'industry_background')):
        v = _list(g(k))
        if v:
            lines.append('%s: %s' % (lab, ', '.join(v[:8])))
    if str(g('career_summary')).strip():
        lines.append('Summary: ' + re.sub(r'\s+', ' ', str(g('career_summary'))).strip()[:400])
    r = re.sub(r'\s+', ' ', str(resume or '')).strip()
    if r:
        lines.append('Resume extract: ' + r[:700])
    return '\n'.join(lines)


def resume_part(embedding_text):
    """The resume section of a stored embedding text (see server.candidate_embed_text)."""
    t = str(embedding_text or '')
    i = t.find('Resume:\n')
    return t[i + 8:] if i >= 0 else ''
