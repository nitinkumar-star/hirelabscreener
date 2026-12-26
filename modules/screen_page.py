"""
Screen Naukri Page — the HireLab Assistant's "Search page" screener as a normal
ATS web page (#screen), so it also works where the Chrome extension's side
panel cannot be opened (e.g. Claude in Chrome cannot open chrome-extension://).

The recruiter pastes a whole Naukri Resdex search-results page (Ctrl+A,
Ctrl+C) and picks a mandate. The server then runs EXACTLY the extension's two
steps, by calling the same functions the extension routes call:

  1. split   modules/assistant.py  split_page()    (= POST /api/assistant/split)
  2. screen  modules/naukri_screen.py screen_cards() (= POST /api/extension/screen),
             in batches of 12 cards like the extension, with the duplicate check

and adds, per card, the fields read in code from the card (name, experience,
CTC, location, current/previous company + title, education, preferred
locations, key skills, headline) and the "already in ATS" matches with date.

A full page (60-100 cards) takes 1-3 minutes, longer than one request should
wait (gunicorn --timeout 180), so screening runs as a background job:

  POST /api/screen-page          {mandate_id, page_text} -> 202 {job_id, ...}
  GET  /api/screen-page/<job_id> -> {status: running|done|error, stage, done, total,
                                     rows: [...], counts, warnings, error}
  GET  /screen-page.js           the page script (index.html loads it)

Verdicts on this page: SHORTLIST (= the screener's "open"), MAYBE, SKIP,
UNKNOWN (the AI gave no answer for that card). The API keeps the raw
open/maybe/skip in verdict_raw, so nothing changes for the extension.

Design rules
  - Additive: no new table, no schema change. Jobs live in memory for 30
    minutes (one gunicorn worker); nothing pasted is stored beyond what
    screen_cards already keeps (screen_runs, same as the extension).
  - Never fetches Naukri; the only input is the pasted text.
  - Same access as the extension: logged in, mandate of the caller's company,
    recruiter scope (modules/access.py + _load_mandate). Freelancers are not
    on the freelancer allowlist, so they get 403 like for the extension.
  - Phone numbers and e-mail addresses are removed (naukri_screen.redact)
    before any text goes to the AI or into a job.
"""

import re
import time
import secrets
import threading

import os

from flask import Blueprint, Response, request, jsonify, copy_current_request_context

from modules.shared import get_db, effective_company_id, real_user_id, is_company_admin, login_required, _core
from modules import naukri_screen as ns

bp = Blueprint('screen_page', __name__, url_prefix='/api/screen-page')
pages = Blueprint('screen_page_ui', __name__)     # serves /screen-page.js (repo root)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BATCH = ns.MAX_PROFILES_PER_CALL      # 12 cards per screen_cards call, as the extension sends
JOB_TTL = 30 * 60                     # seconds a finished job stays readable
MAX_RUNNING_PER_USER = 2
MAX_PAGE_CHARS = 250000               # = assistant.MAX_SPLIT_CHARS

VERDICT_LABEL = {'open': 'SHORTLIST', 'maybe': 'MAYBE', 'skip': 'SKIP'}

_jobs = {}
_jobs_lock = threading.Lock()


# ══════════════════════════════════════════════════════════════════════════
#  Card fields, read in code (best effort: a field the card does not show is '')
# ══════════════════════════════════════════════════════════════════════════
_LABELS = [
    ('location', r'current\s*location|location|loc\.'),
    ('current', r'current(?:ly)?|curr\.|present'),
    ('previous', r'previous|prev\.|past'),
    ('education', r'education|edu\.|qualification'),
    ('pref', r'pref(?:erred)?\.?\s*loc(?:ations?|\.)?'),
    ('skills', r'key\s*skills|skills'),
    ('also', r'may\s*also\s*know'),
    ('notice', r'notice(?:\s*period)?'),
]
# the label word must end there ("Currently" is not "Current" + "ly ..." text,
# "Lockheed" is not "loc."): no letter may follow it
_LABEL_RX = [(k, re.compile(r'^\s*(?:%s)(?![A-Za-z])\s*(?::|-|\u2013)?\s*(.*)$' % rx, re.I)) for k, rx in _LABELS]
_NOISE = re.compile(r'^(save|saved|view|view phone|call|download|shortlist|comment|similar profiles?|'
                    r'verified.*|premium|active|new|[\d,]+\s+similar profiles|view phone number|call candidate|candidate default profile|cv|more|\+\s*\d+ more|\d+\s*(?:d|days?|hrs?|h)\s*ago|modified.*|active.*ago|'
                    r'select|add to|send (?:mail|nvite|invite)|message|ai_text|hidden gem|trending|actively applying)$', re.I)
_MONEY = re.compile(r'(?:₹|rs\.?|inr)?\s*\d{1,3}(?:\.\d{1,2})?\s*(?:lacs?|lakhs?|lpa|crores?|cr)\b|not\s+disclosed', re.I)
_EXP = re.compile(r'(?<![\d.])\d{1,2}(?:\.\d{1,2})?\s*(?:y|yrs?|years?)\b(?:\s*\d{1,2}\s*(?:m|mos?|months?)\b)?', re.I)
_EXPECTS = re.compile(r'expect(?:s|ed|ing)?\s*:?\s*((?:₹|rs\.?|inr)?\s*\d{1,3}(?:\.\d{1,2})?\s*(?:lacs?|lakhs?|lpa|crores?|cr))', re.I)
_SINCE = re.compile(r'\s+(?:since|from)\s+[A-Za-z]{3,9}\.?\s*\'?\d{2,4}.*$|\s*\((?:\d|[A-Za-z]{3}).*\)\s*$', re.I)


def _label(line):
    """(kind, value after the label) or (None, line)."""
    for k, rx in _LABEL_RX:
        m = rx.match(line)
        if m:
            return k, m.group(1).strip()
    return None, line


def _title_company(s):
    """'Sales Engineer at ABB India Ltd since Feb '18' -> ('Sales Engineer', 'ABB India Ltd')."""
    s = _SINCE.sub('', str(s or '').strip()).strip(' ,;-')
    if not s:
        return '', ''
    m = re.match(r'^(.*?)\s+(?:at|@|with)\s+(.+)$', s, re.I)
    if m:
        return m.group(1).strip(' ,;-'), m.group(2).strip(' ,;-')
    if ',' in s:
        a, b = s.split(',', 1)
        return a.strip(), b.strip()
    return s, ''


def _clean_list(v, n=12):
    out = []
    for x in re.split(r'[,;|•]+', str(v or '')):
        x = x.strip(' .')
        if x and x.lower() not in [o.lower() for o in out]:
            out.append(x[:60])
        if len(out) >= n:
            break
    return out


def card_fields(text, name=''):
    """Fields read off one Naukri search-result card. Pure function."""
    from modules import card_facts as cf
    t = str(text or '')
    lines = [l.strip() for l in t.split('\n') if l.strip()]
    nm = str(name or '').strip() or (lines[0] if lines else '')
    f = {'name': nm[:80], 'experience': cf.parse_exp(t), 'ctc': cf.parse_ctc(t), 'expected_ctc': None,
         'notice': cf.parse_notice(t), 'location': '', 'current_title': '', 'current_company': '',
         'previous': '', 'education': '', 'preferred_locations': [], 'key_skills': [], 'headline': ''}
    if f['notice'] is None:                      # Naukri's "15 Days or less" / "1 Month" line
        for l in lines:
            mm = re.match(r'^(\d{1,3})\s*days?\s*(?:or\s*less)?$', l, re.I)
            if mm:
                f['notice'] = int(mm.group(1))
                break
            mm = re.match(r'^(\d)\s*months?(?:\s*or\s*less)?$', l, re.I)
            if mm:
                f['notice'] = int(mm.group(1)) * 30
                break
    m = _EXPECTS.search(t)
    if m:
        f['expected_ctc'] = cf.parse_ctc(m.group(1))
    body = lines[1:] if lines and lines[0].strip().lower() == nm.strip().lower() else lines
    pending, unlabelled, seen_label = None, [], False
    vals, lists, listing = {}, {}, None          # lists: Naukri writes each skill and city on its own line
    for l in body:
        if _NOISE.match(l):
            if listing == 'skills' and lists[listing]:
                listing = None                   # the skills are over, the buttons of the card begin
            continue
        kind, rest = _label(l)
        if kind:
            seen_label = True
            listing = kind if kind in ('skills', 'also', 'pref') and not rest and kind not in vals else None
            if listing:
                lists[listing] = []
            if rest:
                vals.setdefault(kind, rest)
                pending = None
            else:
                pending = kind
            continue
        if pending:
            vals.setdefault(pending, l)
            pending = None
            if listing:
                lists[listing].append(l)
            continue
        if listing:
            l = l.strip(' |')                    # Naukri ends each skill with a bar: "Cost Estimation |"
            if len(l) > 60 or '|' in l and listing != 'also':       # the headline under the skills
                listing = None
            elif l:
                lists[listing].append(l)
            continue
        if not seen_label:
            unlabelled.append(l)
    for k, v in lists.items():
        if v:
            vals[k] = '; '.join(v)
    # current / previous role
    cur = vals.get('current') or ''
    f['previous_only'] = not cur and cf.previous_only(t)
    if not cur and not f['previous_only']:
        cur = cf.current_line(t)
        cur = re.sub(r'^\s*(?:current(?:ly)?|curr\.?|present)\s*[:\-]?\s*', '', cur, flags=re.I)
    f['current_title'], f['current_company'] = _title_company(cur)
    if vals.get('previous'):
        pt, pc = _title_company(vals['previous'])
        f['previous'] = (pt + (' at ' + pc if pc else ''))[:160]
    f['education'] = re.sub(r'\s+', ' ', vals.get('education', ''))[:160]
    f['preferred_locations'] = _clean_list(vals.get('pref'), 8)
    f['key_skills'] = _clean_list(vals.get('skills') or vals.get('also'), 25)
    # location: a labelled one, else the text after the pay on the summary line,
    # else the first short place-like line among the summary lines
    loc = vals.get('location', '')
    if not loc:
        for l in unlabelled:
            if _MONEY.search(l):
                tail = _MONEY.split(l)[-1]
                tail = re.sub(r'^\s*\(?\s*expect[^)]*\)?', '', tail, flags=re.I).strip(' ,;|-()')
                if tail and not re.search(r'\d', tail) and len(tail) <= 60:
                    loc = tail
                    break
    if not loc:
        for l in unlabelled:
            if (len(l) <= 40 and not re.search(r'\d|₹', l) and not _MONEY.search(l)
                    and not re.search(r'\bat\b|@', l, re.I) and l.lower() != nm.lower()):
                loc = l
                break
    f['location'] = loc.strip(' ,;|-')[:80]
    # headline: a longer free-text line before the labelled parts
    for l in unlabelled:
        if (len(l) > 40 and not _EXP.search(l) and not _MONEY.search(l) and l != loc
                and not re.search(r'\b(?:at|@)\b', l)):
            f['headline'] = l[:200]
            break
    return f


# ══════════════════════════════════════════════════════════════════════════
#  Already in the ATS: the screener's duplicate check + the date
# ══════════════════════════════════════════════════════════════════════════
def ats_matches(conn, result):
    """{'exists', 'label', 'matches': [{mandate_id, job, client, stage, where, level, date}]}"""
    d = result.get('dupe')
    if not d:
        return {'exists': False, 'label': '', 'matches': []}
    hits = [d] + list(d.get('others') or [])
    ids = [int(h.get('candidate_id') or 0) for h in hits if h.get('candidate_id')]
    dates = {}
    if ids:
        q = 'SELECT id, created_at FROM candidates WHERE owner_id=? AND id IN (%s)' % ','.join('?' * len(ids))
        for r in conn.execute(q, [effective_company_id()] + ids).fetchall():
            dates[r['id']] = str(r['created_at'] or '')[:10]
    matches = []
    for h in hits:
        matches.append({'candidate_id': h.get('candidate_id'), 'mandate_id': h.get('mandate_id'),
                        'job': h.get('job') or '', 'client': h.get('client') or '', 'stage': h.get('stage') or '',
                        'where': h.get('where') or '', 'level': h.get('level') or '',
                        'date': dates.get(int(h.get('candidate_id') or 0), '')})
    return {'exists': d.get('level') in ('exact', 'strong'), 'label': d.get('label') or '', 'matches': matches}


def _one_line(s):
    return re.sub(r'\s+', ' ', str(s or '')).strip()


def build_row(conn, n, card, result):
    fields = card_fields(card.get('text'), card.get('name'))
    raw = result.get('verdict') or 'unknown'
    reason = _one_line(result.get('reason'))
    d = result.get('dupe')
    if d and d.get('label'):
        pre = '⚠ ' + d['label'] + '. '
        if reason.startswith(pre):
            reason = reason[len(pre):]
    facts = result.get('facts') or {}
    return {'n': n, 'key': card.get('key'), 'name': fields['name'] or card.get('name') or '',
            'verdict': VERDICT_LABEL.get(raw, 'UNKNOWN'), 'verdict_raw': raw,
            'score': result.get('score'), 'reason': reason[:220],
            'flags': [f for f in (result.get('flags') or []) if not str(f).startswith('⚠')][:4],
            'experience': facts.get('exp') if facts.get('exp') is not None else fields['experience'],
            'ctc': facts.get('ctc') if facts.get('ctc') is not None else fields['ctc'],
            'expected_ctc': fields['expected_ctc'], 'notice': facts.get('notice', fields['notice']),
            'location': fields['location'], 'current_title': fields['current_title'],
            'current_company': fields['current_company'] or ('' if fields['previous_only'] else facts.get('company_name') or ''),
            'company_class': facts.get('company') or '',
            'previous': fields['previous'], 'education': fields['education'],
            'preferred_locations': fields['preferred_locations'], 'key_skills': fields['key_skills'],
            'headline': fields['headline'], 'ats': ats_matches(conn, result)}


# ══════════════════════════════════════════════════════════════════════════
#  Jobs
# ══════════════════════════════════════════════════════════════════════════
def _sweep(now=None):
    now = now or time.time()
    with _jobs_lock:
        for jid in [j for j, v in _jobs.items() if v['status'] != 'running' and now - v['updated'] > JOB_TTL]:
            _jobs.pop(jid, None)


def _update(job, **kw):
    with _jobs_lock:
        job.update(kw)
        job['updated'] = time.time()


def _counts(rows):
    c = {'SHORTLIST': 0, 'MAYBE': 0, 'SKIP': 0, 'UNKNOWN': 0, 'in_ats': 0}
    for r in rows:
        c[r['verdict']] = c.get(r['verdict'], 0) + 1
        if r['ats']['exists']:
            c['in_ats'] += 1
    return c


def run_job(job, mandate_id, page_text):
    """The whole screening of one pasted page. Runs in a background thread
    inside a copy of the request context (session, company, user)."""
    core = _core()
    try:
        out = ns_split(core, page_text)
        cards = out['profiles']
        _update(job, stage='screening', total=len(cards), warnings=list(out.get('warnings') or []),
                expected=out.get('expected'))
        conn = get_db()
        try:
            m = conn.execute('SELECT * FROM mandates WHERE id=? AND owner_id=?',
                             (mandate_id, effective_company_id())).fetchone()
            if not m:
                raise ns.ScreenError('Mandate not found, or it is not yours.', 404)
            # the string is fixed for the whole page, even if another one becomes active meanwhile
            from modules.ra_search import page_summary, string_for_page
            sid, runs, lost, n = string_for_page(conn, mandate_id), [], 0, 0
            for x in range(0, len(cards), BATCH):
                batch = cards[x:x + BATCH]
                got = ns.screen_cards(conn, core, m, batch, sid)
                if got.get('run_id'):
                    runs.append(got['run_id'])
                else:
                    lost += len(batch)
                by_key = {r['key']: r for r in got['results']}
                rows = []
                for c in batch:
                    n += 1
                    rows.append(build_row(conn, n, c, by_key.get(c['key']) or
                                          {'verdict': 'unknown', 'reason': 'The AI did not return a verdict for this profile.'}))
                with _jobs_lock:
                    job['rows'].extend(rows)
                    job['done'] = len(job['rows'])
                    if got.get('analysis_id'):
                        job['analysis_ids'].append(got['analysis_id'])
                    job['updated'] = time.time()
            if lost:
                with _jobs_lock:
                    job['warnings'].append('The results are complete, but %d profiles could not be saved to the history.' % lost)
            try:                             # how many cards were pasted, for the Screening check
                from modules.sa_check import note_page
                note_page(conn, mandate_id, runs, out.get('expected'), len(cards), len(cards) - lost)
            except Exception as e:
                print('[screen-page] card count not kept: %s' % e)
            try:
                _update(job, history=page_summary(conn, mandate_id, runs, sid))
            except Exception as e:
                print('[screen-page] history summary failed: %s' % e)
        finally:
            conn.close()
        _update(job, status='done', stage='done', finished=time.time())
    except ns.ScreenError as e:
        _update(job, status='error', stage='error', error=e.msg, code=e.code)
    except Exception as e:
        import traceback
        traceback.print_exc()
        _update(job, status='error', stage='error', code=500,
                error='Screening failed on the server (%s). Please try again.' % type(e).__name__)


def ns_split(core, text):
    from modules.assistant import split_page
    return split_page(core, text)


def _public(job):
    with _jobs_lock:
        rows = list(job['rows'])
        return {'ok': True, 'job_id': job['id'], 'status': job['status'], 'stage': job['stage'],
                'mandate': job['mandate'], 'done': job['done'], 'total': job['total'],
                'expected': job.get('expected'), 'warnings': list(job['warnings']),
                'error': job.get('error') or '', 'counts': _counts(rows), 'rows': rows,
                'analysis_ids': list(job['analysis_ids']),
                # search strings are for company admins only
                'history': job.get('history') if is_company_admin() else None,
                'elapsed': round((job.get('finished') or time.time()) - job['started'], 1)}


# ══════════════════════════════════════════════════════════════════════════
#  Routes
# ══════════════════════════════════════════════════════════════════════════
@bp.route('', methods=['POST'], strict_slashes=False)
@login_required
def start_screen():
    d = request.get_json(silent=True) or {}
    text = str(d.get('page_text') or '')
    if len(text.strip()) < 80:
        return ns._err('Paste the whole Naukri search results page first (Ctrl+A, Ctrl+C on the page).', 400)
    if len(text) > MAX_PAGE_CHARS * 2:
        return ns._err('The pasted text is too long. Paste one search results page at a time.', 400)
    core = _core()
    conn = get_db()
    try:
        m, err = ns._load_mandate(conn, d.get('mandate_id'))
        if err:
            return err
    finally:
        conn.close()
    if not ns._deepseek_key(core):
        return jsonify({'ok': False, 'kind': 'nokey',
                        'error': 'AI is not set up. Add the DeepSeek or Gemini API key in Settings.'}), 400
    uid, co = int(real_user_id() or 0), int(effective_company_id() or 0)
    _sweep()
    with _jobs_lock:
        running = sum(1 for j in _jobs.values() if j['user_id'] == uid and j['status'] == 'running')
        if running >= MAX_RUNNING_PER_USER:
            return ns._err('You already have %d screenings running. Wait for one to finish.' % running, 429)
        jid = 'sp' + secrets.token_hex(10)
        job = {'id': jid, 'user_id': uid, 'company_id': co, 'status': 'running', 'stage': 'splitting',
               'mandate': {'id': m['id'], 'role': m['role'] or '', 'client': m['client'] or ''},
               'done': 0, 'total': 0, 'rows': [], 'warnings': [], 'analysis_ids': [],
               'started': time.time(), 'updated': time.time()}
        _jobs[jid] = job
    text = text[:MAX_PAGE_CHARS]                  # split_page removes phones / e-mails

    @copy_current_request_context
    def work():
        run_job(job, m['id'], text)
    threading.Thread(target=work, name='screen-page-' + jid, daemon=True).start()
    return jsonify({'ok': True, 'job_id': jid, 'status': 'running', 'stage': 'splitting',
                    'poll_url': '/api/screen-page/' + jid, 'mandate': job['mandate']}), 202


@bp.route('/<job_id>', methods=['GET'])
@login_required
def screen_status(job_id):
    _sweep()
    with _jobs_lock:
        job = _jobs.get(str(job_id or ''))
    if (not job or job['user_id'] != int(real_user_id() or 0)
            or job['company_id'] != int(effective_company_id() or 0)):
        return ns._err('Screening not found. It may have expired; press Screen again.', 404)
    return jsonify(_public(job))


@pages.route('/screen-page.js')
def screen_page_js():
    with open(os.path.join(ROOT, 'screen-page.js'), encoding='utf-8') as fh:
        return Response(fh.read(), mimetype='application/javascript', headers={'Cache-Control': 'no-cache'})
