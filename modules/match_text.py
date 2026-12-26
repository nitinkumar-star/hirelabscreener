"""
Company, city and function names — read the same way everywhere (Dec 2026)

Matching Candidates (modules/match_rank.py) and the Naukri Screener
(modules/card_facts.py) both have to answer "is this the same company / city /
kind of job?". They used to do it separately and word for word, so "ABB" was not
"ABB India" and "Bangalore / Bengaluru" was a city of its own.

  companies   same_company(), resolve_companies()
  places      Places (cities, states, NCR, "open to any city")
  functions   function_of_title(), function_from_profile(), relation()

Pure functions only (no database, no Flask), unit tested in test_match_text.py.
"""

import re


def words(text):
    return re.findall(r'[a-z0-9+#]+', str(text or '').lower())


# ══════════════════════════════════════════════════════════════════════════
#  Companies
# ══════════════════════════════════════════════════════════════════════════
# say nothing about WHICH company it is, wherever they stand in the name
_CORP = {'pvt', 'private', 'ltd', 'limited', 'llp', 'inc', 'co', 'corp', 'corporation', 'company', 'india', 'the', 'and'}
# "Schneider" on a CV is "Schneider Electric"; "Tata" is NOT "Tata Power"
_SHORT_OK = {'electric', 'electrical', 'electricals', 'electronics', 'automation', 'industries', 'engineering', 'systems'}
# different companies that start with another company's name
_SIBLINGS = [w.split() for w in (
    'siemens energy', 'siemens gamesa', 'siemens healthineers', 'l t technology', 'l t infotech', 'l t finance',
    'l t metro', 'hitachi energy', 'honda cars', 'panasonic avionics', 'adani green', 'adani ports')]
_SAME = {('larsen', 'toubro'): ('l', 't')}


def company_words(name):
    """The words that identify a company: no 'India', 'Pvt', 'Ltd', '&', nor a note in brackets."""
    s = re.sub(r'\([^)]*\)', ' ', str(name or ''))
    s = s.replace('&amp;', '&')
    out = [w for w in words(s) if w not in _CORP]
    for long, short in _SAME.items():
        for i in range(len(out) - len(long) + 1):
            if tuple(out[i:i + len(long)]) == long:
                out[i:i + len(long)] = list(short)
                break
    return out


def _find(have, want):
    n = len(want)
    return [i for i in range(len(have) - n + 1) if have[i:i + n] == want]


def same_company(text, name):
    """True when `text` (an employer, or a line such as "Sales Engineer at ABB
    India Ltd") names the listed company. 'Tata Power' is not 'Tata Projects'."""
    want = company_words(name)
    if not want or len(''.join(want)) < 2:
        return False
    # a bracket in the TEXT may hold the employer, so it is kept there
    have = company_words(str(text or '').replace('(', ' ').replace(')', ' '))
    for i in _find(have, want):
        longer = [s for s in _SIBLINGS if len(s) > len(want) and s[:len(want)] == want and have[i:i + len(s)] == s]
        if not longer:
            return True
    # the short form of the listed name, as the whole employer
    parts = re.split(r'\bat\b|@', str(text or ''), flags=re.I)
    emp = company_words(parts[-1])
    return bool(emp) and len(emp) < len(want) and want[:len(emp)] == emp and len(''.join(emp)) >= 5 \
        and all(w in _SHORT_OK for w in want[len(emp):])


def _names(lst):
    return [str(x).strip() for x in (lst or []) if str(x or '').strip()]


def resolve_companies(companies, client=''):
    """{'target','ok','avoid','group'} with every contradiction settled.

    AI breakdowns can list one company as target ("Schneider Electric India") and,
    as the client's parent, as avoid. Compared by name, avoid would now hide all of
    its people. Owner's decision (Dec 2026): only the CLIENT ITSELF is blocked; a
    company on both lists stays a target and is flagged as the client's group."""
    companies = companies if isinstance(companies, dict) else {}
    target, ok, avoid = _names(companies.get('target')), _names(companies.get('ok')), _names(companies.get('avoid'))
    both = lambda a, b: same_company(a, b) or same_company(b, a)
    is_client = lambda n: bool(client) and both(n, client)
    keep_avoid, group = [], _names(companies.get('group'))
    for a in avoid:
        if not is_client(a) and any(both(a, t) for t in target):
            group.append(a)
        else:
            keep_avoid.append(a)
    if client and not any(is_client(a) for a in keep_avoid):
        keep_avoid.append(client)
    return {'target': [t for t in target if not is_client(t)], 'ok': [o for o in ok if not is_client(o)],
            'avoid': keep_avoid, 'group': group}


# ══════════════════════════════════════════════════════════════════════════
#  Places
# ══════════════════════════════════════════════════════════════════════════
_ALIAS = {
    'bengaluru': 'bangalore', 'banglore': 'bangalore', 'blr': 'bangalore', 'gurugram': 'gurgaon', 'ggn': 'gurgaon',
    'bombay': 'mumbai', 'navi mumbai': 'mumbai', 'thane': 'mumbai', 'madras': 'chennai', 'calcutta': 'kolkata',
    'poona': 'pune', 'pimpri': 'pune', 'chinchwad': 'pune', 'pimpri chinchwad': 'pune', 'baroda': 'vadodara',
    'trivandrum': 'thiruvananthapuram', 'cochin': 'kochi', 'ernakulam': 'kochi', 'vizag': 'visakhapatnam',
    'secunderabad': 'hyderabad', 'new delhi': 'delhi', 'greater noida': 'noida', 'mysuru': 'mysore',
    'mangaluru': 'mangalore', 'hubballi': 'hubli', 'belagavi': 'belgaum', 'nasik': 'nashik', 'allahabad': 'prayagraj',
    'amdavad': 'ahmedabad', 'ahemdabad': 'ahmedabad', 'trichy': 'tiruchirappalli', 'pondicherry': 'puducherry',
    'orissa': 'odisha', 'uttaranchal': 'uttarakhand', 'chattisgarh': 'chhattisgarh', 'gauhati': 'guwahati',
    'chhatrapati sambhajinagar': 'aurangabad', 'delhi ncr': 'ncr', 'ncr delhi': 'ncr', 'tamilnadu': 'tamil nadu',
}
NCR = {'delhi', 'noida', 'gurgaon', 'faridabad', 'ghaziabad', 'ncr'}
_STATES = {
    'andhra pradesh': 'visakhapatnam vijayawada guntur tirupati nellore kurnool rajahmundry',
    'assam': 'guwahati dibrugarh silchar jorhat', 'bihar': 'patna gaya muzaffarpur bhagalpur',
    'chhattisgarh': 'raipur bhilai bilaspur durg korba', 'goa': 'panaji margao vasco',
    'gujarat': 'ahmedabad vadodara surat rajkot gandhinagar bhavnagar jamnagar anand bharuch ankleshwar vapi '
               'mehsana morbi halol gandhidham kutch valsad',
    'haryana': 'gurgaon faridabad panipat sonipat ambala karnal hisar rohtak manesar bahadurgarh',
    'himachal pradesh': 'shimla baddi solan', 'jammu and kashmir': 'jammu srinagar',
    'jharkhand': 'ranchi jamshedpur dhanbad bokaro',
    'karnataka': 'bangalore mysore mangalore hubli belgaum tumkur',
    'kerala': 'kochi thiruvananthapuram kozhikode calicut thrissur kollam kottayam palakkad',
    'madhya pradesh': 'indore bhopal jabalpur gwalior ujjain dewas ratlam pithampur satna rewa sagar',
    'maharashtra': 'mumbai pune nashik nagpur aurangabad kolhapur solapur ahmednagar sangli satara jalgaon amravati',
    'odisha': 'bhubaneswar cuttack rourkela sambalpur angul jharsuguda',
    'punjab': 'ludhiana chandigarh mohali amritsar jalandhar patiala bathinda rajpura',
    'rajasthan': 'jaipur jodhpur udaipur kota ajmer bhiwadi alwar bikaner neemrana',
    'tamil nadu': 'chennai coimbatore madurai salem tiruchirappalli hosur tirunelveli erode vellore',
    'telangana': 'hyderabad warangal karimnagar nizamabad',
    'uttar pradesh': 'noida ghaziabad lucknow kanpur agra varanasi prayagraj meerut gorakhpur bareilly aligarh moradabad',
    'uttarakhand': 'dehradun haridwar roorkee rudrapur kashipur haldwani pantnagar',
    'west bengal': 'kolkata howrah siliguri durgapur asansol haldia kharagpur',
}
_STATE_OF = {c: st for st, cs in _STATES.items() for c in cs.split()}
_OPEN = {'anywhere', 'any', 'any where', 'pan india', 'all india', 'any location', 'open to relocate', 'open to any location',
         'willing to relocate', 'relocate', 'flexible', 'anywhere in india', 'across india', 'all over india', 'ready to relocate'}
_COUNTRY = {'india', 'bharat'}
# "Anywhere in South India" is the south only. 'delhi' stands for Delhi NCR here.
_REGIONS = {
    'south': {'andhra pradesh', 'karnataka', 'kerala', 'tamil nadu', 'telangana', 'puducherry'},
    'north': {'delhi', 'haryana', 'himachal pradesh', 'jammu and kashmir', 'punjab', 'rajasthan', 'uttar pradesh', 'uttarakhand'},
    'west': {'goa', 'gujarat', 'maharashtra', 'rajasthan'},
    'east': {'bihar', 'jharkhand', 'odisha', 'west bengal'},
    'north east': {'assam'},
    'central': {'chhattisgarh', 'madhya pradesh'},
}
_REGION = re.compile(r'\b(north ?east|south|north|west|east|central)(?:ern)?(?: (?:india|indian|zone|region|part|parts|side|states?)\b|$)')
_ANYWHERE = re.compile(r'^any ?(?:where|location|city)\b(?: (in|across|within|near|around)\b)?(?: the\b)?\s*')
_KNOWN = sorted(set(_ALIAS) | set(_STATE_OF) | set(_STATES) | NCR, key=len, reverse=True)


def city(name):
    n = ' '.join(words(name))
    return _ALIAS.get(n, n)


def split_places(text):
    items = text if isinstance(text, (list, tuple, set)) else [text]
    out = []
    for t in items:
        t = re.sub(r'jammu\s*(?:&|and)\s*kashmir', 'Jammu Kashmir', str(t or ''), flags=re.I)
        out += [p.strip() for p in re.split(r'[,;/|()\n]|\band\b|\bor\b', t, flags=re.I) if p.strip()]
    return out


def _region(text):
    return set().union(*(_REGIONS['north east' if r.replace(' ', '') == 'northeast' else r] for r in _REGION.findall(text)))


class Places:
    """The places in one location text (or list). .cities / .states are normal
    names; .any is True when it says "anywhere". "India" means anywhere only when
    it stands alone: "Kochi, India" is Kochi. "Remote" says nothing about moving.
    .open holds the states of a wide wish such as "Anywhere in South India"."""

    def __init__(self, text):
        self.cities, self.states, self.open, self.any = set(), set(), set(), False
        country = False
        for p in split_places(text):
            n = ' '.join(words(p))
            if n in _OPEN:
                self.any = True
            elif _ANYWHERE.match(n):
                self._anywhere(n)
            elif _REGION.search(n) and not any((' %s ' % k) in (' %s ' % n) for k in _KNOWN):
                self.open |= _region(n)
            elif n in _COUNTRY:
                country = True
            elif n in ('remote', 'work from home', 'wfh', ''):
                continue
            else:
                self._add(n)
        if country and not (self.cities or self.states or self.open):
            self.any = True

    def _anywhere(self, n):
        m = _ANYWHERE.match(n)
        rest = n[m.end():]
        if not rest or rest in _OPEN or rest in _COUNTRY:
            self.any = True
        elif _REGION.search(rest):
            self.open |= _region(rest)
        elif any((' %s ' % k) in (' %s ' % rest) for k in _KNOWN):
            p = Places('')
            p._add(rest)
            self.cities |= p.cities
            self.open |= p.states
        elif not m.group(1):
            self.any = True                       # "anywhere is fine"
        # "anywhere in the Gulf": a place we do not know says nothing about this job

    def _add(self, n):
        c = _ALIAS.get(n, n)
        if c == 'jammu kashmir':
            c = 'jammu and kashmir'
        if c in _STATES:
            self.states.add(c)
        elif c in _STATE_OF or c in NCR:
            self.cities.add(c)
        else:
            # "Bangalore Urban", "nearby MP territory": a known place inside a longer text
            hit = next((k for k in _KNOWN if (' %s ' % k) in (' %s ' % n)), '')
            if hit:
                self._add(hit)
            elif re.search(r'\bmp\b', n):
                self.states.add('madhya pradesh')
            elif re.search(r'\bup\b', n):
                self.states.add('uttar pradesh')
            else:
                self.cities.add(c)

    def __bool__(self):
        return bool(self.cities or self.states or self.open or self.any)


def place_fit(have, job):
    """100 = there, 60 = same state only, 30 = elsewhere, None = cannot tell."""
    if job.any or not job:
        return None
    if not have:
        return None
    if have.any or have.cities & job.cities:
        return 100
    if (have.cities & NCR) and (job.cities & NCR):
        return 100
    have_st = {_STATE_OF[c] for c in have.cities if c in _STATE_OF} | ({'delhi'} if have.cities & NCR else set())
    job_wide = job.states | job.open
    if (have_st | have.states) & job_wide:
        return 100
    job_st = {_STATE_OF[c] for c in job.cities if c in _STATE_OF}
    if have.open & (job_wide | job_st | ({'delhi'} if job.cities & NCR else set())):
        return 100
    if (have_st | have.states) & job_st:
        return 60
    return 30


def place_spellings(name):
    """Every way one place may be written on a card (for free-text search)."""
    p = Places(name)
    states = p.states | p.open
    out = set(p.cities) | states
    for st in states:
        out |= set(_STATES.get(st, '').split())
    if p.cities & {'ncr'}:
        out |= NCR
    out |= {a for a, c in _ALIAS.items() if c in out}
    return out - ({'anand', 'sagar', 'kota', 'rewa'} - set(p.cities))      # also first names


# ══════════════════════════════════════════════════════════════════════════
#  Functions (what kind of work the person does)
# ══════════════════════════════════════════════════════════════════════════
FUNCTIONS = {
    'sales': 'Sales', 'bd': 'Business development', 'marketing': 'Marketing', 'product': 'Product management',
    'presales': 'Application / tendering', 'service': 'Service', 'production': 'Production', 'quality': 'Quality',
    'procurement': 'Procurement', 'design': 'Design', 'rnd': 'R&D', 'projects': 'Projects / site',
    'maintenance': 'Maintenance', 'training': 'Training', 'digital': 'Digital product', 'it': 'IT / software',
    'data': 'Data / analytics', 'analyst': 'Business analysis', 'hr': 'HR', 'finance': 'Finance',
}
# Which functions a recruiter would still look at for a job in this function.
# Owner's decision (Dec 2026): project sales and key accounts ARE sales;
# application and tendering are nearby; service is not.
NEARBY = {
    'sales': ('bd', 'marketing', 'presales', 'product'), 'bd': ('sales', 'marketing', 'presales'),
    'marketing': ('product', 'bd', 'sales'), 'product': ('marketing', 'presales', 'bd', 'sales'),
    'presales': ('sales', 'design', 'product'), 'service': ('projects', 'maintenance'),
    'production': ('quality',), 'quality': ('production',), 'procurement': (), 'design': ('rnd', 'presales'),
    'rnd': ('design',), 'projects': ('service',), 'maintenance': ('service',),
    'training': ('service', 'presales', 'product'), 'digital': ('it', 'product', 'analyst'),
    'it': ('data', 'digital'), 'data': ('it', 'analyst'), 'analyst': ('digital', 'data', 'it'), 'hr': (), 'finance': (),
}
# Read top to bottom, first hit wins, so the specific titles stand first
# ("After Sales Service Engineer" is service, "Sales Trainer" is training).
_TITLE = [(k, re.compile(rx, re.I)) for k, rx in (
    ('training', r'\b(trainer|training|faculty|instructor)\b'),
    ('service', r'\bafter[ -]?sales\b|\bcustomer (support|service|care)\b'),
    ('sales', r'\bservice sales\b|\bsales[ ,&/-]+(and )?service\b'),
    ('digital', r'\b(digital product|product owner|scrum master)\b'),
    ('analyst', r'\bbusiness analyst\b'),
    ('sales', r'\bsales\b(?! ?force)|\bsalesman\b|\bselling\b|\bkey account|\bkam\b|\baccount manager\b|'
              r'\b(area|territory|regional|zonal|branch|channel|dealer|distribution) (head|manager|specification manager)\b|'
              r'\bspecification (manager|engineer|executive)\b|\brelationship manager\b'),
    ('bd', r'\bbusiness development\b|\bbusiness developer\b|\bbd[me]?\b|\bmarket development\b'),
    ('product', r'\bproduct (manager|management|head|lead|specialist|marketing|engineer)\b|\bportfolio\b'),
    ('marketing', r'\bmarketing\b|\bbrand\b|\bcommunications?\b'),
    ('presales', r'\bpre[ -]?sales\b|\bapplications? (engineer|specialist|manager|engineering)\b|\btender|\bestimat|'
                 r'\bproposals?\b|\bbid\b|\bcosting\b|\bquotation|\btechno[ -]?commercial\b'),
    ('procurement', r'\bprocure|\bpurchas|\bsourcing\b|\bbuyer\b|\bsupply chain\b|\bscm\b|\bvendor (development|management)\b|'
                    r'\bstores?\b|\blogistics\b|\bmaterials? (manager|management)\b'),
    ('quality', r'\bquality\b|\bqa\b|\bqc\b|\bqa/qc\b|\binspection\b|\binspector\b'),
    ('production', r'\bproduction\b|\bmanufactur|\bplant (head|manager)\b|\bassembly\b|\bshop ?floor\b|\bppc\b|\bfactory\b'),
    ('rnd', r'\br ?& ?d\b|\bresearch\b|\bproduct design\b|\bfirmware\b|\bembedded\b|\bhardware (engineer|design)'),
    ('data', r'\bdata (scientist|analyst|engineer|governance|quality)|\bmachine learning\b|\bai\b|\bml\b|\bgenai\b|\banalytics\b'),
    ('it', r'\bsoftware\b|\bdeveloper\b|\bfull ?stack\b|\bdevops\b|\bsap (consultant|abap)|\bsystem administrator\b|'
           r'\bnetwork engineer\b|\bprogrammer\b|\bit (manager|support|engineer|executive|head)\b'),
    ('service', r'\bservices?\b|\bfield engineer\b|\bretrofit'),
    ('design', r'\bdesign|\bdraughts|\bdraftsm|\bcad\b|\bdetailing\b'),
    ('projects', r'\bprojects?\b|\bsite\b|\bcommissioning\b|\berection\b|\binstallation\b|\bexecution\b|\bconstruction\b'),
    ('maintenance', r'\bmaintenance\b|\bo ?& ?m\b|\butility\b|\butilities\b'),
    ('hr', r'\bhuman resource|\bhr\b|\brecruit|\btalent acquisition\b'),
    ('finance', r'\bfinance\b|\baccountant\b|\baccounts\b|\baudit|\btaxation\b'),
)]
# the stored function tags / role family (Insight capture) -> our function
_TAGS = {
    'sales': 'sales', 'channel sales': 'sales', 'key account management': 'sales', 'technical sales': 'sales',
    'key account / project sales': 'sales', 'business development': 'bd', 'marketing': 'marketing',
    'product management': 'product', 'application engineering': 'presales', 'pre-sales': 'presales', 'presales': 'presales',
    'application / pre-sales engineering': 'presales', 'tendering': 'presales', 'service & support': 'service',
    'after sales service': 'service', 'service / field': 'service', 'procurement': 'procurement', 'supply chain': 'procurement',
    'procurement / scm': 'procurement', 'quality': 'quality', 'production': 'production', 'manufacturing': 'production',
    'r&d': 'rnd', 'design': 'design', 'design / r&d engineering': 'design', 'project management': 'projects',
    'project execution': 'projects', 'hr': 'hr', 'finance': 'finance',
}


def function_of_title(title):
    """The function a designation states, '' when it states none
    ("Assistant Manager", "Senior Engineer")."""
    t = re.sub(r'\s+', ' ', str(title or '')).strip()
    if not t:
        return ''
    return next((k for k, rx in _TITLE if rx.search(t)), '')


def function_from_profile(tags=(), skills=(), summary=''):
    """For an unclear title only: what the stored tags, else the skills and the
    profile summary, point to. '' unless one function clearly leads."""
    hits = [_TAGS[t] for t in (str(x or '').strip().lower() for x in tags or ()) if t in _TAGS]
    if hits:
        return max(dict.fromkeys(hits), key=hits.count)
    n = {}
    for s in skills or ():
        f = function_of_title(s)
        if f:
            n[f] = n.get(f, 0) + 1
    for k, rx in _TITLE:
        c = len(rx.findall(str(summary or '')))
        if c:
            n[k] = n.get(k, 0) + min(c, 2)
    top = sorted(n.values(), reverse=True)
    if not top or (len(top) > 1 and top[0] == top[1]):
        return ''
    return max(n, key=n.get)


def function_of_job(role, titles=()):
    """The job's function: its own title, else what most fitting titles say."""
    f = function_of_title(role)
    if f:
        return f
    got = [x for x in (function_of_title(t) for t in titles or ()) if x]
    return max(dict.fromkeys(got), key=got.count) if got else ''


def relation(person_fn, job_fn):
    """'same' | 'nearby' | 'other' | '' (one of the two is not known)."""
    if not person_fn or not job_fn:
        return ''
    if person_fn == job_fn:
        return 'same'
    return 'nearby' if person_fn in NEARBY.get(job_fn, ()) else 'other'
