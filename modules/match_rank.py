"""
Matching Candidates — the score behind the tab (v3, Dec 2026)

One question: which people already in the ATS should a recruiter call for this
job? Every person the user may see is scored; the AI vector is ONE part of the
score, not the way in, so the tab also works with no vector and no AI account.

Order of the list
    tier 0   same function as the job, from the person's CURRENT role
    tier 1   nearby function (marked), or a role that does not say its function
    out      a hard miss (listed only on request, always with the reason)
  inside a tier: by score.

Score (0-100)
    function (22)  same 100, nearby 55, not stated 45
    skills   (20)  the job's CORE items, with part credit (words, skill dictionary)
    ai       (15)  vector similarity against the database average; left out when absent
    exp      (10)  experience against the job's band
    location (10)  city, else state
    company  (10)  target / acceptable / other
    title    (8)   how close the designation is to the job's fitting titles
    ctc      (5)   current CTC against the budget

A part the JOB does not ask for is left out of the weighting. A field the PERSON
has empty is shown as "?", counted low (UNKNOWN) and flagged "check details", so
a thin profile stays visible but does not outrank a strong complete one.

Hard misses: another function (stated in the current title), experience far
outside the band, CTC more than 20% over budget (listed on request), current
company on the avoid list or the client itself, an excluded term in the current
title or company, or a rejection by this same client before.

Company, city and function names are read by modules/match_text.py, shared with
the Naukri Screener. Pure functions only (no database, no Flask), unit tested in
test_match_rank.py and test_match_audit.py.
"""

import math
import re

from modules import match_text as mt

WEIGHTS = {'function': 22, 'skills': 20, 'role': 15, 'exp': 10, 'location': 10, 'company': 10, 'title': 8, 'ctc': 5}
UNKNOWN = 40          # what an empty field on the person counts for
OVER_OK = 1.2         # up to 20% over budget stays in the list (owner's decision, Dec 2026)
FIT_AT = 55           # over-budget people at or above this are offered: "N people fit but are over budget"
SKILL_HIT = 60        # an item counts as found from this credit on
OUT_CAP = 44          # an out-of-range person never scores above this
AI_WEIGHT = 0.6       # once the AI has checked a person, its score carries 60%

# ── text helpers ─────────────────────────────────────────────────────────
def tokens(text):
    return re.findall(r'[a-z0-9&+#]+', str(text or '').lower())


class Haystack:
    """A candidate's text, tokenised once, for fast whole-phrase lookups."""

    def __init__(self, text):
        self.s = ' ' + ' '.join(tokens(text)) + ' '
        self._stems = None
        self._set = None

    def has(self, phrase):
        want = tokens(phrase)
        if not want:
            return False
        return (' ' + ' '.join(want) + ' ') in self.s

    def has_norm(self, phrase):
        """has() for a phrase that is already normalised; a plural counts too."""
        if self._set is None:
            self._set = set(self.s.split())
        first, _sp, rest = phrase.partition(' ')
        if not rest:
            return first in self._set or (first + 's') in self._set
        # the set look-up skips nearly every search through the long resume text
        return first in self._set and ((' ' + phrase + ' ') in self.s or (' ' + phrase + 's ') in self.s)

    @property
    def stems(self):
        if self._stems is None:
            if self._set is None:
                self._set = set(self.s.split())
            self._stems = {_stem(w) for w in self._set}
        return self._stems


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


city, split_places = mt.city, mt.split_places


# ── skills with part credit ──────────────────────────────────────────────
# words that say nothing about WHICH skill an item asks for
_FILLER = set('a an the of in on to for with and or by from at as is etc sales sale sell selling skill skills knowledge '
              'experience management manager handling good strong work working ability field solution solutions product '
              'products promotion generation target targets order orders relevant related using understanding exposure '
              'expertise proficiency hands proven background industry'.split())


def _stem(w):
    if len(w) > 4 and w.endswith('ies'):
        return w[:-3] + 'y'
    return w[:-1] if len(w) > 3 and w.endswith('s') and not w.endswith('ss') else w


def _base():
    import skill_taxonomy
    return skill_taxonomy.BASE


def _dictionary_keys(phrases):
    hay = Haystack(' ; '.join(phrases))
    return [k for k, v in _base().items() if any(hay.has_norm(' '.join(tokens(a))) for a in v['aliases'])]


def _prepare(item):
    """Pre-computes, once per job, what part credit needs for one core item."""
    base = _base()
    want = {}
    for k in _dictionary_keys(item['any']):
        for near, credit in [(k, 1.0)] + sorted((base[k].get('near') or {}).items()):
            if near in base:
                want.setdefault(k, []).append((credit, [' '.join(tokens(a)) for a in base[near]['aliases']]))
    item['_keys'] = want
    item['_words'] = []
    for p in item['any']:
        ws = {_stem(t) for t in tokens(p) if t not in _FILLER and len(t) > 1}
        if len(ws) >= 2:
            item['_words'].append(ws)
    return item


def item_credit(item, hay):
    """0-100 for one core item. A full phrase is 100. Else the better of:
    the skill dictionary (the item's skills or their nearby skills), and the
    share of the item's important words that are present (half or more)."""
    if any(hay.has(p) for p in item['any']):
        return 100
    best = 0.0
    if item.get('_keys'):
        got = []
        for opts in item['_keys'].values():
            got.append(max((c for c, al in opts if any(hay.has_norm(a) for a in al)), default=0.0))
        best = 0.6 * max(got) + 0.4 * sum(got) / len(got)
    for ws in item.get('_words') or ():
        share = sum(1 for w in ws if w in hay.stems) / len(ws)
        if share >= 0.5:
            best = max(best, 0.9 * share)
    return int(round(100 * best))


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
    places = mt.Places(locs)
    any_loc = not places or places.any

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
    client = str(g('client') or '').strip()
    companies = mt.resolve_companies(bd.get('companies'), client)
    titles = [str(x).strip() for x in (bd.get('titles') or []) if str(x).strip()]
    role = str(g('role') or '').strip()
    return {
        'exp_min': exp_min, 'exp_max': exp_max, 'ctc_max': ctc_max,
        'locations': [] if any_loc else locs, 'places': mt.Places('') if any_loc else places,
        'items': [_prepare(i) for i in items[:15]],
        'excluded': [str(x).strip() for x in (bool_excluded or []) if str(x).strip()],
        'titles': titles, 'fit_titles': titles or ([role] if role else []),
        'target': companies['target'], 'ok': companies['ok'], 'avoid': companies['avoid'], 'group': companies['group'],
        'client': client, 'function': mt.function_of_job(role, titles),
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
    if ctc <= cmax * OVER_OK:
        return 40, 'over budget by %d%% (%g LPA)' % (round((ctc / cmax - 1) * 100), ctc)
    return 0, 'over budget (%g LPA)' % ctc


OPEN_TO_MOVE = 70       # between the same state (60) and the job's own city (100)


def _loc_part(loc, pref, spec):
    job = spec['places']
    if not job:
        return None, ''
    have, want = mt.Places(loc), mt.Places(pref)
    if have.any and not (have.cities or have.states):      # "India" as the CURRENT place is no place
        have.any = False
    have.states, have.open = have.states | have.open, set()
    here, wide = mt.place_fit(have, job), mt.place_fit(want, job)
    want.any, want.open = False, set()                     # what is left: cities and states named one by one
    named = mt.place_fit(want, job)
    if wide == 100 and here != 100 and named != 100:       # "India", "Anywhere in South India": may move, is not there
        return OPEN_TO_MOVE, 'open to relocate'
    got = [x for x in (here, named) if x is not None]
    if not got:
        return None, 'location not known'
    best = max(got)
    return best, {100: '', 60: 'same state'}.get(best, 'relocation')


_LEVEL = set('sr senior jr junior assistant asst deputy dy associate lead head chief executive officer engineer specialist '
             'manager agm dgm gm vp i ii iii of the and for in'.split())


def _title_part(designation, spec):
    """(0-100, best fitting title). Full phrase 100; else shared words, where the
    words that say what the job is count double against level words."""
    if not spec['fit_titles']:
        return None, ''
    have = {_stem(t) for t in tokens(designation)}
    if not have:
        return None, ''
    hay, best, name = Haystack(designation), 0.0, ''
    for t in spec['fit_titles']:
        if hay.has(t):
            return 100, t
        ws = {_stem(w) for w in tokens(t)}
        wt = lambda w: 0.5 if w in _LEVEL else 1.0
        tot = sum(wt(w) for w in ws)
        core = [w for w in ws if w not in _LEVEL]
        sh = sum(wt(w) for w in ws & have) / tot if tot and any(w in have for w in core) else 0.0
        if sh > best:
            best, name = sh, t
    return int(round(95 * best)), (name if best >= 0.6 else '')


def _function_part(c, designation, spec):
    """(points or None, person's function, how it was read, relation)"""
    fn, how = mt.function_of_title(designation), 'title'
    if not fn:
        tags = _list(c('function_tags')) + _list(c('role_family'))
        fn = mt.function_from_profile(tags, _list(c('key_skills')) + _list(c('key_skill_tags')), c('career_summary'))
        how = 'profile' if fn else ''
    rel = mt.relation(fn, spec['function'])
    pts = None if not spec['function'] else {'same': 100 if how == 'title' else 85, 'nearby': 55, 'other': 15}.get(rel, 45)
    return pts, fn, how, rel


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
    get = lambda k: g(k) if g(k) is not None else ''
    designation, company = str(g('designation') or ''), str(g('company') or '')
    current = Haystack(designation + ' ' + company)
    whole = Haystack(' '.join([designation, company, str(g('career_summary') or ''),
                               ' '.join(_list(g('key_skills'))), ' '.join(_list(g('secondary_skills'))),
                               ' '.join(_list(g('key_skill_tags'))), ' '.join(_list(g('domain_tags'))),
                               ' '.join(_list(g('product_handles'))), ' '.join(_list(g('function_tags'))),
                               str(text or '')]))
    flags, hard = [], []
    parts = {}

    # function, from the current role
    parts['function'], fn, how, rel = _function_part(get, designation, spec)
    job_fn, wrong_fn = mt.FUNCTIONS.get(spec['function'], ''), ''
    if rel == 'nearby':
        flags.append('nearby function: ' + mt.FUNCTIONS[fn])
    elif rel == 'other' and how == 'title':
        wrong_fn = 'Works in %s; this job needs %s' % (mt.FUNCTIONS[fn], job_fn)
    elif rel == 'other':
        flags.append('looks like %s, check' % mt.FUNCTIONS[fn])
    tier = 0 if rel == 'same' or not spec['function'] else 1

    # AI similarity (None: no vector for the person or the job)
    parts['role'] = role_part(sim, mean, std) if sim is not None else None
    parts['title'], title_hit = _title_part(designation, spec)

    # skills
    found = []
    if spec['items']:
        credit = [(item_credit(it, whole), it['label']) for it in spec['items']]
        found = [l for c_, l in credit if c_ >= SKILL_HIT]
        parts['skills'] = int(round(sum(c_ for c_, _l in credit) / float(len(credit))))
        skills = {'hit': len(found), 'total': len(credit), 'missing': [l for c_, l in credit if c_ < SKILL_HIT][:6]}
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
    over = ''
    if parts['ctc'] == 0:
        over = 'Current CTC %g LPA is over the %g LPA budget' % (ctc, spec['ctc_max'])

    parts['location'], n = _loc_part(g('location'), g('preferred_location'), spec)
    if n:
        flags.append(n)

    # companies
    target = group = False
    if company:
        if spec['client'] and mt.same_company(company, spec['client']):
            hard.append('Works at the client (%s)' % company)
        elif any(mt.same_company(company, a) for a in spec['avoid']):
            hard.append('Current company %s is on the avoid list' % company)
        target = any(mt.same_company(company, t) for t in spec['target'])
        group = any(mt.same_company(company, t) for t in spec['group'])
    if spec['target'] or spec['ok']:
        parts['company'] = None if not company else 100 if target else \
            70 if any(mt.same_company(company, o) for o in spec['ok']) else 40
    else:
        parts['company'] = None
    if spec.get('client_limits'):                            # only when the admin switched it on
        from modules import ma_limits
        lim = ma_limits.on_profile(spec['client_limits'], company, text)
        if lim.get('client_limit'):
            hard.insert(0, lim['client_limit'])
            target = False
        elif lim.get('limit_check'):
            flags.insert(0, 'check client limit: %s' % lim['limit_check'])
    if group:
        flags.insert(0, "client's group: check")
    if target:
        flags.insert(0, 'target co.')

    # excluded boolean terms: hard only in the current title / company; a skill
    # such as "sales to EPC" or an old job in the resume is a flag, not a miss
    for term in spec['excluded']:
        if current.has(term):
            hard.append('Has "%s", which this job excludes' % term)
            break
        if whole.has(term):
            flags.append('mentions %s' % term)
            break

    # empty fields: count low, say so
    asked = {'exp': spec['exp_min'] or spec['exp_max'], 'ctc': spec['ctc_max'], 'location': spec['places'],
             'company': spec['target'] or spec['ok'], 'title': spec['fit_titles']}
    blank = [k for k, a in asked.items() if a and parts.get(k) is None]
    if len(blank) >= 2 or not designation:
        flags.append('check details')

    # weighted total over what the job asks for
    tot = wsum = 0.0
    for k, w in WEIGHTS.items():
        v = parts.get(k)
        if v is None and k in blank:
            v = UNKNOWN
        if v is not None:
            tot += v * w
            wsum += w
    full = max(0.0, min(100.0, tot / wsum if wsum else 0.0))
    if wrong_fn:
        hard.append(wrong_fn)
    only_over = bool(over) and not hard
    if over:
        hard.append(over)
    final = min(full, OUT_CAP) if hard else full
    seen, fl = set(), []
    for f in flags:
        if f.lower() not in seen:
            seen.add(f.lower())
            fl.append(f)
    return {'score': round(final, 1), 'rule_score': round(final, 1), 'parts': parts, 'skills': skills,
            'flags': fl[:6], 'out_of_range': bool(hard), 'why_out': hard[:3], 'title_fit': title_hit,
            'tier': tier, 'function': mt.FUNCTIONS.get(fn, ''), 'function_match': rel,
            'over_budget_fit': only_over and full >= FIT_AT, 'full_score': round(full, 1),
            'why': _why(designation, company, fn, how, rel, target, title_hit, found, skills, exp, ctc, parts, sim)}


def _why(designation, company, fn, how, rel, target, title_hit, found, skills, exp, ctc, parts, sim):
    """One short line: why this person is on the list."""
    bits = []
    if fn:
        bits.append(mt.FUNCTIONS[fn] + {'same': ' now', 'nearby': ' now (nearby function)'}.get(rel, '')
                    + ('' if how == 'title' else ', read from the profile'))
    elif designation:
        bits.append('function not clear from "%s"' % designation[:40])
    if company:
        bits.append(('at target company ' if target else 'at ') + company[:40])
    if title_hit:
        bits.append('title fits' if parts['title'] >= 95 else 'title close to "%s"' % title_hit[:40])
    if skills:
        bits.append('%d of %d core skills%s' % (skills['hit'], skills['total'], (': ' + found[0][:40]) if found else ''))
    if exp and parts['exp'] == 100:
        bits.append('%g yrs fits' % exp)
    if ctc and parts['ctc'] == 100:
        bits.append('in budget')
    if parts['location'] == 100:
        bits.append('right location')
    if sim is None:
        bits.append('no AI score yet')
    return ' \u00b7 '.join(bits)


def include_over_budget(row):
    """The recruiter chose to see people who fit but cost more: back in range, flagged."""
    if row.get('over_budget_fit') and row['out_of_range']:
        row.update(out_of_range=False, score=row['full_score'], rule_score=row['full_score'], over_budget=True)
        row['flags'] = ['over budget'] + row['flags']
    return row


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
    row['over_budget_fit'] = False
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
