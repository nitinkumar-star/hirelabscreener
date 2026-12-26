"""
Google AI trial (Dec 2026)

Before the profile AI moves from Jina to Google, the main admin compares both on
50 people and 2 real jobs. This page changes nothing in Matching:

  /admin/google-trial                       the page (main admin only)
  GET  /api/admin/google-trial              jobs to choose from + the latest trial and its result
  POST /api/admin/google-trial/start        {"jobs":[id, id]}  choose the people; nothing is sent yet
  POST /api/admin/google-trial/step         {"trial":id}  read a few texts with Google; the page repeats it
  POST /api/admin/google-trial/verdict      {"trial":id,"job":id,"verdict":"google|old|same"}

What is sent: the same profile text the old AI read, without the person's name,
phone numbers, e-mail addresses, links, birth date and parents' names; and the
JD without the client's name. The vectors go to their own table (embed_trial_vecs).
The vectors, scores and settings that Matching uses are only read here.
"""

import hashlib
import json
import re

from flask import Blueprint, Response, jsonify, redirect, request

from modules import register_migration
from modules.shared import _core, current_user, effective_company_id, get_db, login_required, real_user_id

bp = Blueprint('embed_trial', __name__)

MODEL = 'gemini-embedding-2'
URL = 'https://generativelanguage.googleapis.com/v1beta/models/%s:embedContent' % MODEL
DIM = 768
USD_PER_M = 0.20                      # text input; https://ai.google.dev/gemini-api/docs/pricing
PER_JOB = 25
GOOD_MAX, BAD_MAX, STEP = 10, 8, 4
TEXT_MAX, JD_MAX = 6000, 20000        # profiles: the length the old AI reads
GOOD = {'interested', 'updated cv awaited', 'shared with client', 'interview inprocess', 'offered', 'placed', 'joined'}
BAD = {'not suitable'}                # client rejections and "not interested" do not say the profile was wrong

_URL_RX = re.compile(r'(?:https?://|www\.)\S+|\b(?:linkedin|github)\.com/\S*', re.I)
_BIRTH = re.compile(r'\b(?:date of birth|birth ?date|d\.?\s?o\.?\s?b\.?)\b\W{0,5}[\w/.,-]+(?:\s+[\w,]+){0,2}', re.I)
_PARENT = re.compile(r"\b(?:father|mother|husband|spouse|wife)(?:['’]?s)?\s+name\b\W{0,5}(?:(?:mr|mrs|ms|shri|smt|late)\.?\s+)*\w+(?:\s+\w+)?", re.I)


@register_migration
def _migrate(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS embed_trials (
        id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, created_by INTEGER, created_at TEXT,
        data TEXT NOT NULL, tokens INTEGER DEFAULT 0)''')
    conn.execute('''CREATE TABLE IF NOT EXISTS embed_trial_vecs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, kind TEXT NOT NULL, ref_id INTEGER NOT NULL,
        text_hash TEXT NOT NULL, vec BLOB NOT NULL, tokens INTEGER DEFAULT 0, created_at TEXT,
        UNIQUE(company_id, kind, ref_id, text_hash))''')
    conn.commit()


def _guard():
    if (current_user() or {}).get('role') != 'admin':
        return jsonify({'error': 'Only the main admin can use this page.'}), 403


def _err(msg, code=400):
    return jsonify({'error': msg}), code


# ── text that leaves the ATS ──────────────────────────────────────────────
def _without(text, words):
    for w in words:
        text = re.sub(r'(?<!\w)' + re.escape(w) + r'(?!\w)', ' ', text, flags=re.I)
    return text


def clean_text(text, name=''):
    """A profile without name, phones, e-mails, links, birth date and parents' names."""
    from modules.naukri_screen import redact
    text = str(text or '')
    if name and text.startswith(name.strip()):
        text = text[len(name.strip()):]
    text = _PARENT.sub(' ', _BIRTH.sub(' ', _URL_RX.sub(' ', text)))
    text = _without(redact(text), [w for w in re.findall(r"[^\W\d_]+", name or '') if len(w) > 2])
    return re.sub(r'[ \t]+', ' ', text).strip()


def _person_text(conn, cid, co):
    c = conn.execute('SELECT * FROM candidates WHERE id=? AND owner_id=?', (cid, co)).fetchone()
    if not c:
        return ''
    raw = c['embedding_text'] if c['embedding_vec'] and c['embedding_text'] else _core().candidate_embed_text(c, conn)
    return clean_text(raw[:TEXT_MAX], c['name'] or '')


def _job_text(conn, mid, co):
    m = conn.execute('SELECT * FROM mandates WHERE id=? AND owner_id=?', (mid, co)).fetchone()
    if not m:
        return ''
    text = clean_text(_core().mandate_jd_text(m, for_embedding=True))[:JD_MAX]
    return _without(text, [m['client'].strip()] if len((m['client'] or '').strip()) > 2 else [])


def _google(text, kind, key):
    """(vector, tokens). RuntimeError carries a message for the page."""
    import requests as rq
    # this model takes the task inside the text, not as a parameter
    body = ('task: search result | query: ' if kind == 'job' else 'title: none | text: ') + text
    try:
        r = rq.post(URL, headers={'x-goog-api-key': key, 'Content-Type': 'application/json'}, timeout=40,
                    json={'content': {'parts': [{'text': body}]}, 'embedContentConfig': {'outputDimensionality': DIM}})
    except Exception as e:
        raise RuntimeError('Google could not be reached (%s). Press Continue to try again.' % type(e).__name__)
    try:
        d = r.json()
    except Exception:
        d = {}
    if r.status_code != 200:
        why = str(((d.get('error') or {}) if isinstance(d, dict) else {}).get('message') or '')[:200].replace(key, '[key]')
        head = {429: 'Google says the limit or the balance of this key is used up.',
                401: 'Google did not accept the Gemini key.', 403: 'Google did not accept the Gemini key.'}.get(
                    r.status_code, 'Google answered with error %d.' % r.status_code)
        raise RuntimeError((head + ' ' + why).strip())
    vec = (d.get('embedding') or {}).get('values') or []
    if len(vec) != DIM:
        raise RuntimeError('Google sent an answer of an unexpected size (%d numbers).' % len(vec))
    return vec, int((d.get('usageMetadata') or {}).get('promptTokenCount') or 0) or len(body) // 4


# ── who takes part ────────────────────────────────────────────────────────
def _jobs(conn, co):
    """Active jobs with an old-AI JD vector, the most useful for a comparison first."""
    no = _marked_no(conn, co)
    out = {r['id']: {'id': r['id'], 'role': r['role'] or '', 'client': r['client'] or '', 'good': 0, 'bad': 0}
           for r in conn.execute("SELECT m.id, m.role, m.client FROM mandates m JOIN mandate_vectors v ON v.mandate_id=m.id "
                                 "WHERE m.owner_id=? AND m.status='active' AND v.embedding_vec IS NOT NULL", (co,))}
    for r in conn.execute('SELECT id, copied_from, mandate_id, stage FROM candidates WHERE owner_id=? AND embedding_vec IS NOT NULL', (co,)):
        j = out.get(r['mandate_id'])
        if j:
            s = (r['stage'] or '').strip().lower()
            j['good'] += s in GOOD
            j['bad'] += s in BAD
    for mid, keys in no.items():
        if mid in out:
            out[mid]['bad'] += len(keys)
    return sorted(out.values(), key=lambda j: (-min(j['good'], j['bad']), -(j['good'] + j['bad']), j['id']))


def _marked_no(conn, co):
    out = {}
    for r in conn.execute("SELECT mandate_id, person_key FROM match_feedback WHERE company_id=? AND verdict='no'", (co,)):
        try:
            out.setdefault(r['mandate_id'], set()).add(int(r['person_key']))
        except (TypeError, ValueError):
            pass
    return out


def choose(conn, co, jobs):
    """Up to 25 different people for each job:
    [{'id', 'job', 'group': good | bad | new | other}]"""
    from modules import match_text as mt
    from modules.matching import _person_key
    no = _marked_no(conn, co)
    rows = conn.execute('SELECT id, copied_from, mandate_id, stage, designation, (embedding_vec IS NOT NULL) AS old '
                        "FROM candidates WHERE owner_id=? AND TRIM(COALESCE(designation,''))<>'' ORDER BY id DESC", (co,)).fetchall()
    used, out = set(), []

    def take(mid, group, some, most):
        n = 0
        for r in some:
            if n >= most:
                break
            k = _person_key(r)
            if k not in used:
                used.add(k)
                out.append({'id': r['id'], 'job': mid, 'group': group})
                n += 1
        return n
    stage = lambda r: (r['stage'] or '').strip().lower()
    for m in jobs:
        mid, fn = m['id'], mt.function_of_job(m['role'] or '')
        marked = no.get(mid, set())
        refused = lambda r: _person_key(r) in marked or r['id'] in marked
        n = take(mid, 'good', (r for r in rows if r['old'] and r['mandate_id'] == mid and stage(r) in GOOD and not refused(r)), GOOD_MAX)
        n += take(mid, 'bad', (r for r in rows if r['old'] and ((r['mandate_id'] == mid and stage(r) in BAD) or refused(r))), BAD_MAX)
        same = [r for r in rows if not fn or mt.function_of_title(r['designation']) == fn]
        n += take(mid, 'new', (r for r in same if not r['old']), PER_JOB - n)
        n += take(mid, 'other', (r for r in same if r['old'] and r['mandate_id'] != mid), PER_JOB - n)
    return out


# ── the trial ─────────────────────────────────────────────────────────────
def _trial(conn, co, tid=None):
    r = conn.execute('SELECT * FROM embed_trials WHERE company_id=?' + (' AND id=?' if tid else '') + ' ORDER BY id DESC LIMIT 1',
                     (co, tid) if tid else (co,)).fetchone()
    if not r:
        return None
    t = json.loads(r['data'])
    t.update(id=r['id'], tokens=r['tokens'] or 0, created_at=r['created_at'])
    return t


def _save(conn, t, add=0):
    keep = {k: t[k] for k in ('jobs', 'people', 'done', 'skipped', 'verdicts')}
    conn.execute('UPDATE embed_trials SET data=?, tokens=tokens+? WHERE id=?', (json.dumps(keep), add, t['id']))
    conn.commit()
    t['tokens'] += add


def _items(t):
    return [('job', j) for j in t['jobs']] + [('person', p['id']) for p in t['people']]


def _todo(t):
    return [(k, i) for k, i in _items(t) if '%s:%d' % (k, i) not in t['done'] and '%s:%d' % (k, i) not in t['skipped']]


def _ordered_right(rank, good, bad):
    """Of all pairs (good fit, not suitable): in how many % is the good fit higher?"""
    pairs = [(g, b) for g in good for b in bad if g in rank and b in rank]
    return round(100.0 * sum(rank[g] < rank[b] for g, b in pairs) / len(pairs)) if pairs else None


def result(conn, co, t):
    from modules.matching import _vec
    core = _core()
    google = {}
    for key, h in t['done'].items():
        kind, ref = key.split(':')
        r = conn.execute('SELECT vec FROM embed_trial_vecs WHERE company_id=? AND kind=? AND ref_id=? AND text_hash=?',
                         (co, kind, int(ref), h)).fetchone()
        if r:
            google[key] = list(_vec(r['vec']))
    people = {}
    for p in t['people']:
        c = conn.execute('SELECT id, name, designation, company, embedding_vec FROM candidates WHERE id=? AND owner_id=?', (p['id'], co)).fetchone()
        if c and 'person:%d' % c['id'] in google:
            v = _vec(c['embedding_vec'])
            people[c['id']] = {'id': c['id'], 'name': c['name'] or '', 'title': c['designation'] or '', 'company': c['company'] or '',
                               'old': list(v) if v is not None else None, 'group': p['group'], 'job': p['job']}
    out = []
    for mid in t['jobs']:
        m = conn.execute('SELECT m.role, m.client, v.embedding_vec FROM mandates m LEFT JOIN mandate_vectors v ON v.mandate_id=m.id '
                         'WHERE m.id=? AND m.owner_id=?', (mid, co)).fetchone()
        jg = google.get('job:%d' % mid)
        if not m or not jg:
            continue
        jo = _vec(m['embedding_vec'])
        jo = list(jo) if jo is not None else []
        g_sim = {i: core.cosine(jg, google['person:%d' % i]) for i in people}
        o_sim = {i: core.cosine(jo, p['old']) for i, p in people.items() if p['old'] and jo and len(p['old']) == len(jo)}
        g_all = {i: n for n, i in enumerate(sorted(g_sim, key=lambda i: (-g_sim[i], i)), 1)}
        g_rank = {i: n for n, i in enumerate(sorted(o_sim, key=lambda i: g_all[i]), 1)}     # among people both have read
        o_rank = {i: n for n, i in enumerate(sorted(o_sim, key=lambda i: (-o_sim[i], i)), 1)}

        def row(i):
            p = people[i]
            return {'id': i, 'name': p['name'], 'title': p['title'], 'company': p['company'],
                    'group': p['group'] if p['job'] == mid else ('new' if p['group'] == 'new' else 'other'),
                    'old': o_rank.get(i), 'google': g_rank.get(i), 'google_all': g_all[i]}
        good = [i for i, p in people.items() if p['job'] == mid and p['group'] == 'good']
        bad = [i for i, p in people.items() if p['job'] == mid and p['group'] == 'bad']
        out.append({'id': mid, 'role': m['role'] or '', 'client': m['client'] or '', 'people': len(people),
                    'good': len(good), 'bad': len(bad), 'verdict': t['verdicts'].get(str(mid), ''),
                    'old_right': _ordered_right(o_rank, good, bad), 'google_right': _ordered_right(g_rank, good, bad),
                    'old_order': [row(i) for i in sorted(o_rank, key=o_rank.get)],
                    'google_order': [row(i) for i in sorted(g_rank, key=g_rank.get)],
                    'new': [row(i) for i in sorted(g_all, key=g_all.get) if i not in o_rank]})
    return out


def _view(conn, co, t):
    if not t:
        return None
    left = len(_todo(t))
    usd = t['tokens'] * USD_PER_M / 1e6
    out = {'id': t['id'], 'created_at': t['created_at'], 'total': len(_items(t)), 'left': left, 'people': len(t['people']),
           'skipped': len(t['skipped']), 'tokens': t['tokens'], 'usd': round(usd, 4)}
    if not left:
        n = conn.execute('SELECT COUNT(*) FROM candidates WHERE owner_id=?', (co,)).fetchone()[0]
        sizes = [r[0] for r in conn.execute("SELECT tokens FROM embed_trial_vecs WHERE company_id=? AND kind='person'", (co,))]
        out['all_people'] = n
        out['all_usd'] = round(n * sum(sizes) / len(sizes) * USD_PER_M / 1e6, 2) if sizes else None
        out['jobs'] = result(conn, co, t)
    return out


@bp.route('/api/admin/google-trial', methods=['GET'])
@login_required
def show():
    """Google AI trial: jobs to choose from, and the latest trial with both rankings. Changes nothing."""
    no = _guard()
    if no:
        return no
    co = effective_company_id()
    conn = get_db()
    try:
        c = conn.execute('SELECT name FROM companies WHERE id=?', (co,)).fetchone()
        return jsonify({'ok': True, 'company': c['name'] if c else '', 'key_set': bool(_core().get_setting('gemini_api_key', '')),
                        'jobs': _jobs(conn, co), 'trial': _view(conn, co, _trial(conn, co))})
    finally:
        conn.close()


@bp.route('/api/admin/google-trial/start', methods=['POST'])
@login_required
def start():
    no = _guard()
    if no:
        return no
    want = (request.get_json(silent=True) or {}).get('jobs')
    if not isinstance(want, list) or len(want) != 2 or not all(type(x) is int for x in want) or want[0] == want[1]:
        return _err('Choose two different jobs.')
    co = effective_company_id()
    conn = get_db()
    try:
        by = {j['id']: j for j in _jobs(conn, co)}
        if any(x not in by for x in want):
            return _err('Choose jobs from the list.')
        people = choose(conn, co, [by[x] for x in want])
        if not people:
            return _err('No people were found for these jobs.')
        data = {'jobs': want, 'people': people, 'done': {}, 'skipped': [], 'verdicts': {}}
        tid = conn.execute('INSERT INTO embed_trials (company_id,created_by,created_at,data) VALUES (?,?,?,?)',
                           (co, real_user_id(), _core().ts(), json.dumps(data))).lastrowid
        conn.commit()
        return jsonify({'ok': True, 'trial': _view(conn, co, _trial(conn, co, tid))})
    finally:
        conn.close()


def _posted_trial(conn, co):
    d = request.get_json(silent=True) or {}
    return d, _trial(conn, co, d['trial']) if type(d.get('trial')) is int and d['trial'] > 0 else None


@bp.route('/api/admin/google-trial/step', methods=['POST'])
@login_required
def step():
    no = _guard()
    if no:
        return no
    core, co = _core(), effective_company_id()
    key = core.get_setting('gemini_api_key', '')
    if not key:
        return _err('No Gemini key is set. Add it in Settings first.')
    conn = get_db()
    try:
        _d, t = _posted_trial(conn, co)
        if not t:
            return _err('Trial not found', 404)
        for kind, ref in _todo(t)[:STEP]:
            name = '%s:%d' % (kind, ref)
            text = _job_text(conn, ref, co) if kind == 'job' else _person_text(conn, ref, co)
            if len(text) < 20:
                t['skipped'].append(name)
                _save(conn, t)
                continue
            h = hashlib.sha256(('%s|%d|%s' % (MODEL, DIM, text)).encode()).hexdigest()[:32]
            used = 0
            if not conn.execute('SELECT 1 FROM embed_trial_vecs WHERE company_id=? AND kind=? AND ref_id=? AND text_hash=?',
                                (co, kind, ref, h)).fetchone():          # already read in an earlier trial: no second bill
                try:
                    vec, used = _google(text, kind, key)
                except RuntimeError as e:
                    return _err(str(e), 502)
                conn.execute('INSERT OR IGNORE INTO embed_trial_vecs (company_id,kind,ref_id,text_hash,vec,tokens,created_at) VALUES (?,?,?,?,?,?,?)',
                             (co, kind, ref, h, core._vec_to_blob(vec), used, core.ts()))
            t['done'][name] = h
            _save(conn, t, used)
            if used:
                core.log_api_usage('gemini', MODEL, input_tokens=used, endpoint='google_trial')
        return jsonify({'ok': True, 'trial': _view(conn, co, t)})
    finally:
        conn.close()


@bp.route('/api/admin/google-trial/verdict', methods=['POST'])
@login_required
def verdict():
    no = _guard()
    if no:
        return no
    co = effective_company_id()
    conn = get_db()
    try:
        d, t = _posted_trial(conn, co)
        if not t or d.get('job') not in t['jobs']:
            return _err('Trial not found', 404)
        if d.get('verdict') not in ('google', 'old', 'same'):
            return _err('Unknown answer')
        t['verdicts'][str(d['job'])] = d['verdict']
        _save(conn, t)
        return jsonify({'ok': True})
    finally:
        conn.close()


_PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Google AI trial</title><style>
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#F5F6F8;color:#101828;margin:0;padding:24px;font-size:14px;line-height:1.5}
.wrap{max-width:1040px;margin:0 auto}.card{background:#fff;border:1px solid #E4E7EC;border-radius:12px;padding:18px;margin-bottom:14px}
h1{font-size:21px;margin:0 0 4px}h2{font-size:16px;margin:0 0 6px}h3{font-size:14px;margin:0 0 6px}.muted{color:#667085;font-size:13px}
button{border:0;border-radius:8px;padding:10px 16px;font-weight:600;font-size:14px;cursor:pointer;background:#F2F4F7;color:#344054}
button.main,button.on{background:#0f766e;color:#fff}button:disabled{opacity:.45;cursor:default}button:focus-visible,select:focus-visible{outline:2px solid #0f766e;outline-offset:2px}
label{display:block;font-weight:600;margin:12px 0 4px}select{width:100%;padding:9px;border:1px solid #D0D5DD;border-radius:8px;font-size:14px;background:#fff}
.two{display:grid;grid-template-columns:1fr 1fr;gap:18px}.two>div{min-width:0}
.p{display:flex;gap:10px;padding:7px 0;border-top:1px solid #F2F4F7}.p b.n{width:24px;flex:none;text-align:right;color:#667085;font-variant-numeric:tabular-nums}.p>div{min-width:0;overflow-wrap:anywhere}
.t{font-size:12px;font-weight:600;border-radius:6px;padding:1px 7px;white-space:nowrap}.good{background:#D1FADF;color:#05603A}.bad{background:#FEE4E2;color:#912018}.other{background:#F2F4F7;color:#475467}.new{background:#E0F2FE;color:#0B4A6F}
.big{font-size:24px;font-weight:700}.bar{height:10px;background:#F2F4F7;border-radius:5px;overflow:hidden;margin:10px 0}.bar i{display:block;height:100%;background:#0f766e}
.row{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}.err{color:#B42318}@media(max-width:600px){body{padding:14px}.two{gap:10px}.card{padding:13px}.p{gap:6px}.p b.n{width:18px}}
</style></head><body><div class="wrap"><h1>Google AI trial</h1>
<div class="muted" id="sub">Compares the old AI (Jina) with Google on 50 people. Matching does not change.</div><br><div id="out"><div class="card">Loading&hellip;</div></div></div><script>
var D=null,BUSY=false,$=function(i){return document.getElementById(i);};
var TAG={good:'Shortlisted',bad:'Not suitable',other:'Other person','new':'No old AI score'};
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
function num(n){return Number(n||0).toLocaleString('en-IN');}
function usd(n){return n==null?'not known':n<0.01?'under 1 cent':'$'+Number(n).toFixed(2);}
async function api(p,b){var r=await fetch('/api/admin/google-trial'+p,{method:b?'POST':'GET',credentials:'include',headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):undefined});
  var d={};try{d=await r.json();}catch(e){}if(!r.ok||!d.ok)throw new Error(d.error||('The server answered '+r.status));return d;}
async function load(){try{D=await api('');}catch(e){$('out').innerHTML='<div class="card err">'+esc(e.message)+'</div>';return;}
  $('sub').innerHTML='Workspace: <b>'+esc(D.company)+'</b>. Compares the old AI (Jina) with Google on 50 people. Matching does not change.';draw();}
function draw(){var t=D.trial,h='';if(t&&t.left)h=progress(t);else{if(t)h=done(t);h+=form(t);}$('out').innerHTML=h;}
function form(t){
  if(!D.key_set)return '<div class="card"><b>No Gemini key is set.</b><div class="muted">Add it in Settings first.</div></div>';
  if(D.jobs.length<2)return '<div class="card"><b>Two active jobs that the old AI has read are needed.</b></div>';
  var o=function(k){return D.jobs.map(function(j,i){return '<option value="'+j.id+'"'+(i===k?' selected':'')+'>'+esc(j.role+(j.client?' — '+j.client:''))+' ('+j.good+' shortlisted, '+j.bad+' not suitable)</option>';}).join('');};
  return '<div class="card"><h2>'+(t?'Start another trial':'Choose two jobs')+'</h2><div class="muted">Jobs with many shortlisted and many not suitable people give the clearest answer.</div>'
    +'<label for="j1">First job</label><select id="j1">'+o(0)+'</select><label for="j2">Second job</label><select id="j2">'+o(1)+'</select>'
    +'<p class="muted">Google gets the work details and CV text of up to 50 people, and the two JDs. Name, phone, email and links are removed first; other private details written inside a CV can remain. Expected cost: a few cents.</p>'
    +'<button class="'+(t?'':'main')+'" id="go" onclick="start()">Start trial</button> <span class="err" id="e" role="alert"></span></div>';}
function progress(t,err){var d=t.total-t.left;
  return '<div class="card"><h2>'+(BUSY?'Google is reading… keep this page open':'Trial not finished')+'</h2><div class="bar"><i style="width:'+Math.round(d*100/t.total)+'%"></i></div>'
    +'<div class="muted" role="status">'+d+' of '+t.total+' read. Cost so far: '+usd(t.usd)+'</div>'+(err?'<p class="err" role="alert">'+esc(err)+'</p>':'')
    +(BUSY?'':'<div class="row"><button class="main" onclick="run()">Continue</button></div>')+'</div>';}
async function start(){var a=+$('j1').value,b=+$('j2').value;if(a===b){$('e').textContent='Choose two different jobs.';return;}$('go').disabled=true;
  try{D.trial=(await api('/start',{jobs:[a,b]})).trial;}catch(e){$('e').textContent=e.message;$('go').disabled=false;return;}run();}
async function run(){if(BUSY)return;BUSY=true;var err='';
  try{while(D.trial.left){$('out').innerHTML=progress(D.trial);D.trial=(await api('/step',{trial:D.trial.id})).trial;}}catch(e){err=e.message;}
  BUSY=false;if(err)$('out').innerHTML=progress(D.trial,err);else draw();}
function person(p,n){return '<div class="p"><b class="n">'+n+'</b><div><b>'+esc(p.name)+'</b> <span class="t '+p.group+'">'+TAG[p.group]+'</span><div class="muted">'+esc([p.title,p.company].filter(Boolean).join(' · '))+'</div></div></div>';}
function pct(x){return x==null?'—':x+'%';}
function done(t){
  var h='<div class="card"><h2>Trial finished</h2><div>'+t.people+' people'+(t.skipped?' ('+t.skipped+' had too little text)':'')+'. Cost: <b>'+usd(t.usd)+'</b> ('+num(t.tokens)+' tokens). Reading all '+num(t.all_people)+' people of this workspace once would cost about <b>'+usd(t.all_usd)+'</b>.</div>'
    +'<div class="muted">This is a small sample: it shows a direction, not proof.</div></div>';
  return h+t.jobs.map(function(j){
    var few=j.good<5||j.bad<5;
    return '<div class="card"><h2>'+esc(j.role+(j.client?' — '+j.client:''))+'</h2>'
     +'<div class="muted">How often a shortlisted person stands above a not suitable one. 50% is a coin toss, 100% is perfect.</div>'
     +'<div class="two" style="margin:8px 0 14px"><div>Old AI<div class="big">'+pct(j.old_right)+'</div></div><div>Google<div class="big">'+pct(j.google_right)+'</div></div></div>'
     +(few?'<p class="muted">Only '+j.good+' shortlisted and '+j.bad+' not suitable people here, so trust the lists more than the percentages.</p>':'')
     +'<div class="two"><div><h3>Old AI order</h3>'+j.old_order.map(function(p){return person(p,p.old);}).join('')+'</div><div><h3>Google order</h3>'+j.google_order.map(function(p){return person(p,p.google);}).join('')+'</div></div>'
     +(j['new'].length?'<h3 style="margin-top:18px">People the old AI has not read</h3><div class="muted">The number is their place in Google\'s list of all '+j.people+' people.</div>'+j['new'].map(function(p){return person(p,p.google_all);}).join(''):'')
     +'<h3 style="margin-top:18px">Which order would you call from?</h3><div class="row">'+[['google','Google is better'],['old','Old AI is better'],['same','About the same']].map(function(v){
        return '<button class="'+(j.verdict===v[0]?'on':'')+'" aria-pressed="'+(j.verdict===v[0])+'" onclick="say('+j.id+',\''+v[0]+'\')">'+v[1]+'</button>';}).join('')+'</div></div>';}).join('');}
async function say(id,v){try{await api('/verdict',{trial:D.trial.id,job:id,verdict:v});D.trial.jobs.forEach(function(j){if(j.id===id)j.verdict=v;});var y=scrollY;draw();scrollTo(0,y);}catch(e){alert(e.message);}}
load();
</script></body></html>'''


@bp.route('/admin/google-trial', methods=['GET'])
def page():
    if not current_user():
        return redirect('/login')
    if _guard():
        return Response('Only the main admin can open this page.', status=403)
    return Response(_PAGE, mimetype='text/html')
