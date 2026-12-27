"""
Research Pack and RA report card (Research Agent, Wave 4A). Company admins only.

  GET /api/ra/mandate/<id>/pack          what the ATS already knows about this kind of
                                         position, for RA to read before it researches
  GET /api/ra/mandate/<id>/report-card   how RA did on this position, in numbers

Both are counted by code from saved data: no AI call, nothing is stored.

The pack is short on purpose: at most MAX_CHARS characters as the connector sends
it. When it is too long, the lists get shorter from the end (they are sorted by
count) and left_out says how much is missing. It never holds a name, phone or
e-mail of a person: only companies, titles and numbers.

"This kind of position" is the job's function (its title) and its products (the
product skills in its title and Job Breakdown). People in the ATS and people seen
on Naukri pages are counted separately, because the same person can be in both.
"""

import json

from flask import Blueprint

from modules import match_rank as mr, match_text as mt, ra_coverage as cov, ra_people, ra_suggest
from modules.ra_notes import company_key, job
from modules.ra_report import NO_COMPANY, SHORTLISTED, reached
from modules.ra_search import RUN, _admin

bp = Blueprint('ra_pack', __name__, url_prefix='/api/ra')

MAX_CHARS = 8000
SELECTED = {'offered', 'placed', 'joined'}
REJECTED = {'client rejected on paper', 'client rejected after interview', 'not suitable'}
MIN_PEOPLE = 20                    # fewer people say nothing about how good a string is
SIZES = {'companies': 40, 'titles': 25, 'outcomes': 20, 'not_on_list': 25, 'untried': 15}
LIST = {'target': 'on the target list', 'ok': 'acceptable', 'avoid': 'on the avoid list', 'group': "the client's group"}


# ══════════════════════════════════════════════════════════════════════════
#  Who belongs to this kind of position
# ══════════════════════════════════════════════════════════════════════════
class _Kind:
    """The job's function and products, ready to test many people."""

    def __init__(self, spec, role):
        base = mr._base()
        self.function = spec['function']
        self.items = spec['items']
        keys = set(mr._dictionary_keys([role] + [p for i in self.items for p in i['any']]))
        self.products = {k for k in keys if base[k]['category'] == 'product'}
        near = {n for k in self.products for n, c in (base[k].get('near') or {}).items() if c >= 0.7 and base.get(n, {}).get('category') == 'product'}
        self.aliases = [' '.join(mr.tokens(a)) for k in self.products | near for a in base[k]['aliases']]
        self.names = sorted(base[k]['name'] for k in self.products)

    def same_work(self, title, tags=(), skills=(), summary=''):
        if not self.function:
            return True
        fn = mt.function_of_title(title) or mt.function_from_profile(tags, skills, summary)
        return fn == self.function

    def same_product(self, text):
        if not self.aliases and not self.items:
            return True
        hay = mr.Haystack(text)
        if self.aliases:
            return any(hay.has_norm(a) for a in self.aliases)
        return any(mr.item_credit(i, hay) >= mr.SKILL_HIT for i in self.items)


def _ats_people(conn, co, kind):
    """[(company, title, name key)] of the people in the ATS who fit, each person once."""
    from modules.matching import _digits, _person_key
    from modules.naukri_screen import norm_name
    rows = conn.execute('SELECT id, name, copied_from, phone, designation, company, key_skills, key_skill_tags, product_handles, function_tags, role_family, career_summary '
                        'FROM candidates WHERE owner_id=? ORDER BY id DESC', (co,)).fetchall()
    seen, fit = set(), []
    for r in rows:                                         # newest record first, so copies follow it
        keys = {('p', _person_key(r)), ('p', r['id'])} | ({('ph', _digits(r['phone']))} if _digits(r['phone']) else set())
        if keys & seen:
            seen |= keys
            continue
        seen |= keys
        if kind.same_work(r['designation'], mr._list(r['function_tags']) + mr._list(r['role_family']),
                          mr._list(r['key_skills']) + mr._list(r['key_skill_tags']), r['career_summary']):
            fit.append(r)
    out = []
    for i in range(0, len(fit), 200):                      # the long texts in small pieces: the database stays free for others
        part = fit[i:i + 200]
        text = {x['id']: x['embedding_text'] for x in conn.execute(
            'SELECT id, embedding_text FROM candidates WHERE id IN (%s)' % ','.join('?' * len(part)), [r['id'] for r in part]).fetchall()}
        for r in part:
            if kind.same_product(' ; '.join(str(x or '') for x in (r['designation'], r['key_skills'], r['key_skill_tags'], r['product_handles'], r['career_summary'], text.get(r['id'])))):
                out.append((r['company'] or '', r['designation'] or '', norm_name(r['name'])))
    return out


def _seen_people(conn, co, mids, kind):
    """The same from the Naukri pages screened for these jobs, with the latest answer: [(company, title, name key, verdict)]"""
    rows, out = conn.execute(
        'SELECT p.id, p.maybe_same_as, p.company, p.title, p.key_skills, p.name_key, s.verdict, MAX(s.run_id) FROM ra_sightings s JOIN ra_people p ON p.id=s.person_id '
        'WHERE s.company_id=? AND s.mandate_id IN (%s) GROUP BY p.id ORDER BY p.id' % ','.join('?' * len(mids)), [co] + mids).fetchall(), {}
    for r in rows:
        # a card is short: one that the screening did not skip is of this product
        if kind.same_work(r['title'], (), mr._list(r['key_skills'])) and (r['verdict'] in ('open', 'maybe') or kind.same_product('%s ; %s' % (r['title'], r['key_skills']))):
            out[r['maybe_same_as'] or r['id']] = (r['company'] or '', r['title'] or '', r['name_key'], r['verdict'])
    return list(out.values())


# ══════════════════════════════════════════════════════════════════════════
#  Joining the spellings of a company
# ══════════════════════════════════════════════════════════════════════════
class _Companies:
    """Counts per company. "Siemens Ltd" and "SIEMENS India" are one; "Schneider" joins "Schneider Electric"."""

    def __init__(self):
        self.rows = {}

    def add(self, name, person_key, what, n=1):
        name = _plain(name)
        key = company_key(name)
        if len(key) < 2 or key == person_key or ' '.join(sorted(key.split())) == person_key or NO_COMPANY.search(name):
            return
        r = self.rows.setdefault(key, {'names': {}, 'n': {}})
        r['names'][name] = r['names'].get(name, 0) + 1
        r['n'][what] = r['n'].get(what, 0) + n

    def join(self):
        first = {}
        for k in self.rows:
            first.setdefault(k.split()[0], []).append(k)
        for keys in first.values():
            keys.sort(key=lambda k: len(k.split()))
            for k in keys:
                name = max(self.rows[k]['names'], key=self.rows[k]['names'].get)
                longer = [x for x in keys if x in self.rows and len(x.split()) > len(k.split()) and mt.same_company(name, x)]
                if longer:
                    to = max(longer, key=lambda x: sum(self.rows[x]['n'].values()))
                    old = self.rows.pop(k)
                    for part in ('names', 'n'):
                        for a, b in old[part].items():
                            # the full name stays the shown one
                            self.rows[to][part][a] = self.rows[to][part].get(a, 0) + (b if part == 'n' else 0)
        return [(max(r['names'], key=r['names'].get), r['n']) for r in self.rows.values()]


def _plain(text, n=60):
    from modules.naukri_screen import redact
    return ' '.join(redact(text).split())[:n]


def _on_list(name, lists):
    for g in ('avoid', 'target', 'ok', 'group'):
        if any(mt.same_company(name, x) or mt.same_company(x, name) for x in lists[g]):
            return g
    return ''


# ══════════════════════════════════════════════════════════════════════════
#  The pack
# ══════════════════════════════════════════════════════════════════════════
def _strings(conn, co, fid, mid):
    where, v = ('family_id=?', fid) if fid else ('mandate_id=?', mid)
    out = []
    for s in conn.execute('SELECT id, number, text, angle, role FROM ra_strings WHERE company_id=? AND %s AND status IN (?,?) ORDER BY id' % where, (co, v) + RUN).fetchall():
        out.append((dict(s), ra_people.count(conn, co, 'string_id', s['id'])))
    return out


def _line(s, c):
    text = ' '.join(s['text'].split())
    return '%s: %d people, %d Open (%d%%), %d Maybe, %d new. %s%s' % (
        s['number'], c['people'], c['open'], round(100.0 * c['open'] / c['people']), c['maybe'], c['new'],
        ('Angle: %s. ' % _plain(s['angle'], 80)) if s['angle'] else '', text if len(text) <= 260 else text[:260] + ' ... (cut, read it in the search history)')


def size(d):
    """Characters as the connector sends it."""
    return len(json.dumps(dict(d, ok=True), ensure_ascii=False, indent=2))


def _lessons(conn, co, mid):
    """Approved lessons for this job. The pack is still read when they cannot be."""
    try:
        from modules.sa_lessons import for_pack
        return for_pack(conn, co, mid)
    except Exception as e:
        print('[ra_pack] lessons left out:', type(e).__name__, str(e)[:200])
        return ['The lessons could not be read. Tell the user.']


def build(conn, co, mid):
    from modules.matching import _job_context
    from modules.shared import _core
    job(conn, co, mid)
    m = conn.execute('SELECT * FROM mandates WHERE id=? AND owner_id=?', (mid, co)).fetchone()
    spec, prof, _rules = _job_context(conn, _core(), m)
    kind = _Kind(spec, m['role'] or '')
    f = conn.execute('SELECT f.id, f.name FROM ra_job_family j JOIN ra_families f ON f.id=j.family_id AND f.company_id=j.company_id WHERE j.mandate_id=? AND j.company_id=?', (mid, co)).fetchone()
    mids = [mid]
    if f:
        mids = [r[0] for r in conn.execute('SELECT j.mandate_id FROM ra_job_family j JOIN mandates m ON m.id=j.mandate_id AND m.owner_id=j.company_id '
                                           'WHERE j.company_id=? AND j.family_id=? ORDER BY j.mandate_id DESC LIMIT 400', (co, f['id']))]
    lists = mt.resolve_companies(prof.get('companies'), m['client'] or '')
    ats, seen = _ats_people(conn, co, kind), _seen_people(conn, co, mids, kind)

    comps, titles = _Companies(), {}
    for c, t, who in ats:
        comps.add(c, who, 'ats')
        _title(titles, t, 'ats')
    for c, t, who, v in seen:
        comps.add(c, who, 'seen')
        if v in ('open', 'maybe'):
            comps.add(c, who, v)
        _title(titles, t, 'seen')
    done = _Companies()
    for x in mids:
        for c, stages, _moved in reached(conn, co, x):
            for what, group in (('shortlisted', SHORTLISTED), ('selected', SELECTED), ('rejected', REJECTED)):
                if any(s in group for s, _d in stages):
                    done.add(c['company'], '', what)
    rows = sorted(comps.join(), key=lambda r: (-r[1].get('ats', 0) - r[1].get('seen', 0), r[0].lower()))
    N = lambda n, k: n.get(k, 0)
    where = {name: _on_list(name, lists) for name, _n in rows}
    companies = ['%s: %d in ATS, %d seen on Naukri%s' % (name, N(n, 'ats'), N(n, 'seen'), (', ' + LIST[where[name]]) if where[name] else '') for name, n in rows]
    new = sorted((r for r in rows if N(r[1], 'seen') and not where[r[0]]), key=lambda r: (-N(r[1], 'open'), -N(r[1], 'maybe'), -N(r[1], 'seen'), r[0].lower()))
    outcomes = sorted(done.join(), key=lambda r: (-N(r[1], 'selected'), -N(r[1], 'shortlisted'), -N(r[1], 'rejected'), r[0].lower()))

    strings = _strings(conn, co, f['id'] if f else 0, mid)
    big = sorted((x for x in strings if x[1]['people'] >= MIN_PEOPLE), key=lambda x: (-x[1]['open'] / float(x[1]['people']), -x[1]['open'], x[0]['number']))
    half = min(3, len(big) // 2 or len(big))
    untried, listed = {}, 0
    if f:
        sheet = cov.sheet(conn, co, f['id'])
        listed = len(sheet)
        for i in sheet:
            if not i['tried']:
                untried.setdefault(cov.KINDS[i['kind']], []).append(_plain(i['name']))

    miss = []
    if not f:
        miss.append('No family is set for this job, so only this job is counted and there is no coverage sheet. The admin sets it in the RA tab, Screening rules.')
    elif not listed:
        miss.append('The coverage sheet of this family is empty, so nothing can be shown as untried.')
    if not kind.function:
        miss.append('The kind of work is not clear from the job title: people of every function are counted.')
    if not kind.aliases:
        miss.append('No product is named in the job title or Job Breakdown: ' + ('people are counted by its core skills.' if kind.items else 'people of every product are counted.'))
    if not strings:
        miss.append('No recorded search was run yet, so there are no best or weakest strings.')
    elif not big:
        miss.append('No string has %d screened people yet: too few to say which one is good.' % MIN_PEOPLE)
    no_string = conn.execute('SELECT COUNT(DISTINCT group_id) FROM ext_screen_runs WHERE company_id=? AND COALESCE(string_id,0)=0 AND mandate_id IN (%s)' % ','.join('?' * len(mids)), [co] + mids).fetchone()[0]
    if no_string:
        miss.append('%d screenings have no recorded string. Their people are counted, but no string gets the result.' % no_string)

    full = {'companies': companies, 'titles': ['%s: %d in ATS, %d seen on Naukri' % (t['name'], t['ats'], t['seen']) for t in sorted(
                titles.values(), key=lambda t: (-t['ats'] - t['seen'], t['name'].lower()))],
            'outcomes': ['%s: %d shortlisted, %d selected, %d rejected' % (name, N(n, 'shortlisted'), N(n, 'selected'), N(n, 'rejected')) for name, n in outcomes],
            'not_on_list': ['%s: %d seen, %d Open, %d Maybe' % (name, N(n, 'seen'), N(n, 'open'), N(n, 'maybe')) for name, n in new]}
    from modules import ma_limits
    head = {'mandate_id': mid, 'client_limits': ma_limits.lines(conn, co, m['client'] or '')[:12],
            'job': {'role': _plain(m['role'], 120), 'location': _plain(m['location'], 80), 'family': f['name'] if f else '', 'jobs_counted': len(mids),
                    'kind_of_work': mt.FUNCTIONS.get(kind.function, 'not clear'), 'products': kind.names[:10]},
            'people': {'in_ats': len(ats), 'seen_on_naukri': len(seen), 'note': 'One person can be in both numbers.'}}
    tail = {'best_strings': [_line(*x) for x in big[:half]], 'weakest_strings': [_line(*x) for x in reversed(big[half:][-3:])], 'missing': miss}
    tail['lessons'] = _lessons(conn, co, mid)
    share = 1.0
    while True:
        cap = {k: max(3, int(v * share)) for k, v in SIZES.items()}
        out = dict(head, **{k: v[:cap[k]] for k, v in full.items()})
        out['untried'] = {k: v[:cap['untried']] for k, v in untried.items()}
        out.update(tail)
        out['left_out'] = dict({k: len(v) - cap[k] for k, v in full.items() if len(v) > cap[k]},
                               **{'untried ' + k: len(v) - cap['untried'] for k, v in untried.items() if len(v) > cap['untried']})
        if size(out) <= MAX_CHARS or share < 0.08:
            return out
        share *= 0.88


def _title(titles, title, what):
    t = _plain(title, 70).strip(' -,.')
    key = ' '.join(mt.words(t))
    if len(key) < 3 or '[' in t:
        return
    r = titles.setdefault(key, {'name': t, 'ats': 0, 'seen': 0})
    r[what] += 1


@bp.route('/mandate/<int:mid>/pack', methods=['GET'])
@_admin
def pack(conn, co, mid):
    """Research Pack of one mandate: companies, titles, outcomes, best and weakest strings, what is untried. No names of people."""
    return build(conn, co, mid)


# ══════════════════════════════════════════════════════════════════════════
#  The report card
# ══════════════════════════════════════════════════════════════════════════
def _new_companies(conn, co, mid):
    """Companies the admin took from a research note into the Job Breakdown: found by RA and confirmed by a person."""
    out = {}
    for r in conn.execute('SELECT before, after FROM ra_breakdown_changes WHERE company_id=? AND mandate_id=? ORDER BY id', (co, mid)):
        b, a = json.loads(r['before'] or '{}') or {}, json.loads(r['after'] or '{}') or {}
        old = {company_key(x) for g in ('target', 'ok', 'avoid') for x in b.get(g) or []}
        for g in ('target', 'ok'):
            for x in a.get(g) or []:
                if company_key(x) not in old:
                    out.setdefault(company_key(x), x)
    return sorted(out.values(), key=str.lower)


def _by_string(conn, co, mid, people):
    """{string id: {'shortlisted', 'selected'}}: people of the pipeline who were first seen in that string, by name and company."""
    from modules.naukri_screen import norm_name
    first = {}
    for r in conn.execute('SELECT p.id, p.name_key, p.company, p.previous_company, s.string_id FROM ra_sightings s JOIN ra_people p ON p.id=s.person_id '
                          'WHERE s.company_id=? AND s.mandate_id=? AND s.string_id>0 ORDER BY s.run_id, s.card_no', (co, mid)):
        first.setdefault(r['id'], r)
    names = {}
    for r in first.values():
        names.setdefault(r['name_key'], []).append(r)
    out, used = {}, 0
    for c, what in people:
        key = norm_name(c['name'])
        hit = next((r for r in names.get(key, ()) if key and any(ra_people._same_employer(c['company'], x) for x in (r['company'], r['previous_company']))), None)
        if hit:
            used += 1
            n = out.setdefault(hit['string_id'], {'shortlisted': 0, 'selected': 0})
            for w in what:
                n[w] += 1
    return out, used


@bp.route('/mandate/<int:mid>/report-card', methods=['GET'])
@_admin
def report_card(conn, co, mid):
    """How the Research Agent did on one mandate: new companies, results per string, shortlisted, selected, the admin's corrections."""
    job(conn, co, mid)
    people = []
    for c, stages, _moved in reached(conn, co, mid):
        what = [w for w, g in (('shortlisted', SHORTLISTED), ('selected', SELECTED)) if any(s in g for s, _d in stages)]
        if what:
            people.append((c, what))
    per, linked = _by_string(conn, co, mid, people)
    strings = []
    for s, n in _strings(conn, co, 0, mid):
        x = per.get(s['id'], {'shortlisted': 0, 'selected': 0})
        strings.append({'id': s['id'], 'number': s['number'], 'people': n['people'], 'open': n['open'], 'new': n['new'], 'shortlisted': x['shortlisted'], 'selected': x['selected']})
    one = lambda q, *a: conn.execute(q, (co, mid) + a).fetchone()[0]
    fixes = [
        ('search strings rejected', one("SELECT COUNT(*) FROM ra_strings WHERE company_id=? AND mandate_id=? AND created_via='claude' AND status='Rejected'")),
        ('search strings changed before approval', one("SELECT COUNT(*) FROM ra_strings s WHERE s.company_id=? AND s.mandate_id=? AND s.created_via='claude' AND EXISTS "
                                                      "(SELECT 1 FROM ra_string_events e WHERE e.string_id=s.id AND e.event='edited' AND e.via<>'claude')")),
        ('research notes rejected', one("SELECT COUNT(*) FROM ra_notes WHERE company_id=? AND mandate_id=? AND created_via='claude' AND status='rejected'")),
        ('research notes changed by you', one("SELECT COUNT(*) FROM ra_notes n WHERE n.company_id=? AND n.mandate_id=? AND n.created_via<>'claude' AND EXISTS "
                                             "(SELECT 1 FROM ra_notes o WHERE o.company_id=n.company_id AND o.mandate_id=n.mandate_id AND o.version=n.version-1 AND o.created_via='claude')")),
        ('suggested rules rejected', one("SELECT COUNT(*) FROM ra_rules WHERE company_id=? AND mandate_id=? AND created_via='claude' AND status='rejected'")),
        ('screening answers you changed', one("SELECT COUNT(*) FROM screen_feedback WHERE company_id=? AND mandate_id=? AND my_verdict IN ('open','skip') AND ai_verdict<>'' AND ai_verdict<>my_verdict")),
    ]
    run = len(strings)
    total = lambda k: sum(s[k] for s in strings)
    return {'new_companies': _new_companies(conn, co, mid), 'strings_run': run,
            'open_per_string': round(total('open') / float(run), 1) if run else None, 'new_per_string': round(total('new') / float(run), 1) if run else None,
            'shortlisted': sum(1 for _c, w in people if 'shortlisted' in w), 'selected': sum(1 for _c, w in people if 'selected' in w), 'linked_to_a_string': linked,
            'suggestions': ra_suggest.counts(conn, co, mid), 'strings': strings, 'corrections': [{'what': w, 'count': n} for w, n in fixes],
            'note': 'Shortlisted and selected are exact for the job. Per string they are approximate: the ATS compares name and company with the people seen in that search.'}
