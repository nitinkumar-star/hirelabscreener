"""
Google profile AI (Dec 2026)

Moves one company's AI vectors from the old provider (Jina) to Google
(gemini-embedding-2) and back. Page: /admin/google-ai (main admin only).

  1. build    a background thread reads every JD and profile with Google into the
              side table embed_slots. Matching keeps using the old vectors.
  2. switch   the live vectors move to embed_slots, Google's take their place.
  3. back     the same swap in the other direction. Nothing is paid again.

The places that read vectors did not change: candidates.embedding_vec and
mandate_vectors.embedding_vec always hold the provider in use. While a company is
on Google, server.get_setting() answers embedding_api_key / _base_url / _model
with Google's, so the queue, the pause on "no balance" and the messages work as
before; new people and new JDs are read by Google on their own.

Two vectors of different models cannot be compared. During the few seconds of a
swap such pairs are skipped (their size differs) and matching uses the other fields.

Google's similarity numbers have another scale. scale() maps them to the scale of
the old AI, measured on this company's own data at the end of the build, because
the job mail cut-off, the extension's score and the hybrid search use fixed limits.

Every text loses phone numbers, e-mails, links, birth date and parents' names
before it is sent, and the person's name where the ATS knows it.
"""

import hashlib
import json
import os
import re
import sys
import threading
import time

from flask import Blueprint, Response, jsonify, redirect, request

from modules import register_migration
from modules.shared import _core, current_user, effective_company_id, get_db, log_activity, login_required

bp = Blueprint('embed_google', __name__)

MODEL = 'gemini-embedding-2'
BASE = 'https://generativelanguage.googleapis.com/v1beta'
URL = BASE + '/models/%s:embedContent' % MODEL
DIM = 768
USD_PER_M = 0.20                      # text input; https://ai.google.dev/gemini-api/docs/pricing
TEXT_MAX, JD_MAX = 6000, 20000        # the model reads 8,192 tokens
STORED = '"vec"'                      # candidates.embedding: "has a vector"; the numbers are only in embedding_vec
GAP = 0.1                             # seconds between two calls of the build
SETTLE = 60                           # an old call may still be running when the switch starts
SWAP = 100                            # people per write
NO_KB = 'Not available while this workspace uses Google AI (see /admin/google-ai).'

_URL_RX = re.compile(r'(?:https?://|www\.)\S+|\b(?:linkedin|github)\.com/\S*', re.I)
_BIRTH = re.compile(r'\b(?:date of birth|birth ?date|d\.?\s?o\.?\s?b\.?)\b\W{0,5}[\w/.,-]+(?:\s+[\w,]+){0,2}', re.I)
_PARENT = re.compile(r"\b(?:father|mother|husband|spouse|wife)(?:['’]?s)?\s+name\b\W{0,5}(?:(?:mr|mrs|ms|shri|smt|late)\.?\s+)*\w+(?:\s+\w+)?", re.I)


@register_migration
def _migrate(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS embed_switch (
        company_id INTEGER PRIMARY KEY, provider TEXT NOT NULL DEFAULT 'old', job TEXT NOT NULL DEFAULT '',
        error TEXT DEFAULT '', gain REAL DEFAULT 1, shift REAL DEFAULT 0, tokens INTEGER DEFAULT 0, updated_at TEXT DEFAULT '')''')
    # the vectors that are NOT in use: Google's while it is being built, the old ones after the switch
    conn.execute('''CREATE TABLE IF NOT EXISTS embed_slots (
        id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, provider TEXT NOT NULL, kind TEXT NOT NULL,
        ref_id INTEGER NOT NULL, vec BLOB, model TEXT DEFAULT '', text TEXT DEFAULT '', text_hash TEXT DEFAULT '',
        text_version TEXT DEFAULT '', tokens INTEGER DEFAULT 0, created_at TEXT DEFAULT '',
        UNIQUE(company_id, provider, kind, ref_id))''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_embed_slots_hash ON embed_slots(company_id, provider, text_hash)')
    conn.commit()


# ── state ─────────────────────────────────────────────────────────────────
def state(co):
    out = {'provider': 'old', 'job': '', 'error': '', 'gain': 1.0, 'shift': 0.0, 'tokens': 0}
    if co:
        conn = get_db()
        try:
            r = conn.execute('SELECT provider, job, error, gain, shift, tokens FROM embed_switch WHERE company_id=?', (co,)).fetchone()
            if r:
                out.update(dict(r))
        except Exception:                 # first start: the table is not there yet
            pass
        finally:
            conn.close()
    return out


def _set(conn, co, **kw):
    conn.execute('INSERT OR IGNORE INTO embed_switch (company_id) VALUES (?)', (co,))
    kw['updated_at'] = _core().ts()
    conn.execute('UPDATE embed_switch SET %s WHERE company_id=?' % ', '.join(k + '=?' for k in kw), list(kw.values()) + [co])
    conn.commit()


def is_on(co):
    return state(co)['provider'] == 'google'


def any_on(conn):
    try:
        return bool(conn.execute("SELECT 1 FROM embed_switch WHERE provider='google' LIMIT 1").fetchone())
    except Exception:
        return False


def scale(co):
    """(gain, shift): similarity * gain + shift = the number on the old AI's scale."""
    s = state(co)
    return (float(s['gain'] or 1), float(s['shift'] or 0)) if s['provider'] == 'google' else (1.0, 0.0)


def setting(key, co):
    """Google's value of an embedding setting while this company is on Google, else None."""
    if not is_on(co):
        return None
    if key == 'embedding_api_key':
        return _core().get_setting('gemini_api_key', '')
    return {'embedding_base_url': BASE, 'embedding_model': MODEL}.get(key)


# ── text that leaves the ATS ──────────────────────────────────────────────
def without(text, words):
    for w in words:
        text = re.sub(r'(?<!\w)' + re.escape(w) + r'(?!\w)', ' ', text, flags=re.I)
    return text


def clean_text(text, name=''):
    """A text without phones, e-mails, links, birth date, parents' names and the person's name."""
    from modules.naukri_screen import redact
    text, name = str(text or ''), str(name or '').strip()
    if name and text.startswith(name):
        text = text[len(name):]
    text = _PARENT.sub(' ', _BIRTH.sub(' ', _URL_RX.sub(' ', text)))
    text = without(redact(text), [w for w in re.findall(r"[^\W\d_]+", name) if len(w) > 2])
    return re.sub(r'[ \t]+', ' ', text).strip()


def text_hash(text):
    return hashlib.sha256(('%s|%d|%s' % (MODEL, DIM, text)).encode()).hexdigest()[:32]


# ── the call ──────────────────────────────────────────────────────────────
class GoogleError(RuntimeError):
    def __init__(self, msg, status=0, detail=''):
        super().__init__(msg)
        self.status, self.detail = status, detail

    @property
    def fatal(self):
        """Trying again does not help: key or balance."""
        from modules.embed_guard import is_no_balance
        return (self.status in (401, 403) or is_no_balance(self.detail) or
                (self.status == 400 and 'API KEY' in self.detail.upper()))


def call(text, query, key):
    """(vector, tokens) for one cleaned text. query: a JD or a search; else a profile."""
    import requests as rq
    # this model takes the task inside the text, not as a parameter
    body = ('task: search result | query: ' if query else 'title: none | text: ') + text
    try:
        r = rq.post(URL, headers={'x-goog-api-key': key, 'Content-Type': 'application/json'}, timeout=40,
                    json={'content': {'parts': [{'text': body}]}, 'embedContentConfig': {'outputDimensionality': DIM}})
    except Exception as e:
        raise GoogleError('Google could not be reached (%s).' % type(e).__name__)
    try:
        d = r.json()
    except Exception:
        d = {}
    if r.status_code != 200:
        why = str(((d.get('error') or {}) if isinstance(d, dict) else {}).get('message') or '')[:200].replace(key, '[key]')
        head = {429: 'Google says the limit or the balance of this key is used up.',
                401: 'Google did not accept the Gemini key.', 403: 'Google did not accept the Gemini key.'}.get(
                    r.status_code, 'Google answered with error %d.' % r.status_code)
        raise GoogleError((head + ' ' + why).strip(), r.status_code, why)
    vec = (d.get('embedding') or {}).get('values') or []
    if len(vec) != DIM:
        raise GoogleError('Google sent an answer of an unexpected size (%d numbers).' % len(vec))
    return vec, int((d.get('usageMetadata') or {}).get('promptTokenCount') or 0) or len(body) // 4


def embed(texts, kind='document'):
    """Vectors for server._embed_texts(). Raises GoogleError. kind: query (a JD or a search) | document (a profile)."""
    core = _core()
    key = core.get_setting('gemini_api_key', '')
    if not key:
        raise GoogleError('no embedding API key set')
    out, used = [], 0
    try:
        for t in texts:
            v, n = call(clean_text(t)[:JD_MAX] or '-', kind == 'query', key)
            used += n
            out.append(v)
    finally:
        if used:
            core.log_api_usage('gemini', MODEL, input_tokens=used, endpoint='embedding')
    return out


def embed_long(texts, kinds='document'):
    """server.embed_many_long() for Google: one vector per text, None where it failed."""
    core, out = _core(), []
    for i, t in enumerate(texts):
        kind = kinds[i] if isinstance(kinds, (list, tuple)) else kinds
        v = core._embed_texts([t], kind) if str(t or '').strip() else None
        out.append(v[0] if v else None)
    return out


# ── build ─────────────────────────────────────────────────────────────────
_WAITING = "('pending','retrying','processing')"


def job_text(core, m):
    """The JD text that is sent: without the client's name."""
    text = clean_text(core.mandate_jd_text(m, for_embedding=True))[:JD_MAX]
    client = (m['client'] or '').strip()
    return without(text, [client] if len(client) > 2 else [])


def _todo(conn, co, limit=20):
    """[(kind, id)] not read by Google yet, JDs first."""
    miss = ("NOT EXISTS (SELECT 1 FROM embed_slots s WHERE s.company_id=? AND s.provider='google' AND s.kind=? AND s.ref_id=t.id)")
    out = [('job', r['id']) for r in conn.execute('SELECT t.id FROM mandates t WHERE t.owner_id=? AND ' + miss + ' ORDER BY t.id DESC LIMIT ?',
                                                  (co, co, 'job', limit))]
    if len(out) < limit:
        out += [('person', r['id']) for r in conn.execute('SELECT t.id FROM candidates t WHERE t.owner_id=? AND ' + miss + ' ORDER BY t.id DESC LIMIT ?',
                                                          (co, co, 'person', limit - len(out)))]
    return out


def _source(core, conn, co, kind, ref):
    """(cleaned text, profile text to keep, text version) or None when the row is gone."""
    if kind == 'job':
        m = conn.execute('SELECT * FROM mandates WHERE id=? AND owner_id=?', (ref, co)).fetchone()
        return (job_text(core, m), '', core.JD_TEXT_TEMPLATE) if m else None
    c = conn.execute('SELECT * FROM candidates WHERE id=? AND owner_id=?', (ref, co)).fetchone()
    if not c:
        return None
    changed = conn.execute('SELECT 1 FROM embedding_jobs WHERE candidate_id=? AND status IN %s' % _WAITING, (ref,)).fetchone()
    if (c['embedding_status'] == 'completed' and (c['embedding_text'] or '').strip() and not changed
            and c['embedding_text_version'] == core.EMBED_TEXT_TEMPLATE):
        raw, keep = c['embedding_text'], ''            # the text the old AI read; no need to open the CV again
    else:
        raw = keep = core.candidate_embed_text(c, conn)
    return clean_text(raw[:TEXT_MAX], c['name'] or ''), keep, core.EMBED_TEXT_TEMPLATE


def _build_one(core, conn, co, kind, ref, key):
    """Tokens used."""
    src = _source(core, conn, co, kind, ref)
    if not src:
        return 0
    text, keep, version = src
    vec, used, h = None, 0, ''
    if len(text) >= 20:
        h = text_hash(kind + text if kind == 'job' else text)
        same = conn.execute("SELECT vec FROM embed_slots WHERE company_id=? AND provider='google' AND text_hash=? AND vec IS NOT NULL LIMIT 1",
                            (co, h)).fetchone()        # the same person on another job: not paid twice
        if same:
            vec = same['vec']
        else:
            try:
                v, used = call(text, kind == 'job', key)
                vec = core._vec_to_blob(v)
            except GoogleError as e:
                if e.status != 400 or e.fatal:
                    raise
                print('[google-ai] %s %s refused: %s' % (kind, ref, str(e)[:160]))     # this text only; go on
    conn.execute('INSERT OR REPLACE INTO embed_slots (company_id,provider,kind,ref_id,vec,model,text,text_hash,text_version,tokens,created_at) '
                 "VALUES (?,'google',?,?,?,?,?,?,?,?,?)", (co, kind, ref, vec, MODEL, keep, h, version, used, core.ts()))
    conn.execute('UPDATE embed_switch SET tokens=tokens+? WHERE company_id=?', (used, co))
    conn.commit()
    return used


def _stop(co, error):
    conn = get_db()
    try:
        _set(conn, co, job='', error=str(error)[:400])
    finally:
        conn.close()
    print('[google-ai] company %s stopped: %s' % (co, str(error)[:200]))


def _build(core, co):
    used, fails = 0, 0

    def bill():
        nonlocal used
        if used:
            core.log_api_usage('gemini', MODEL, input_tokens=used, endpoint='embedding')
        used = 0
    try:
        while True:
            key = core.get_setting('gemini_api_key', '')
            if not key:
                return _stop(co, 'No Gemini key is set. Add it in Settings first.')
            conn = get_db()
            try:
                items = _todo(conn, co)
                if not items:
                    gain, shift = fit(core, conn, co)
                    _tidy(conn, co)
                    if state(co)['job'] == 'build':
                        _set(conn, co, job='', error='', gain=gain, shift=shift)
                    return
                for kind, ref in items:
                    if state(co)['job'] != 'build':
                        return
                    try:
                        used += _build_one(core, conn, co, kind, ref, key)
                        fails = 0
                    except GoogleError as e:
                        fails += 1
                        if e.fatal or fails >= 6:
                            return _stop(co, e)
                        break
                    time.sleep(GAP)
            finally:
                conn.close()
            if fails:
                time.sleep(min(60, GAP * 40 * 2 ** fails))
            if used > 100000:
                bill()
    finally:
        bill()


def fit(core, conn, co):
    """(gain, shift) that give Google's similarities the average and spread of the old ones."""
    np = getattr(core, '_np', None)
    if np is None or not getattr(core, '_HAS_NUMPY', False):
        return 1.0, 0.0

    def pairs(sql, args):
        by = {}
        for r in conn.execute(sql, args):
            o, g = np.frombuffer(r['o'], dtype=np.float32), np.frombuffer(r['g'], dtype=np.float32)
            if len(o) != DIM and len(g) == DIM:
                by.setdefault(len(o), []).append((o, g))
        got = max(by.values(), key=len) if by else []
        unit = lambda k: (lambda m: m / np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-9))(np.asarray([x[k] for x in got], dtype=np.float32))
        return (unit(0), unit(1)) if got else (None, None)
    slot = "JOIN embed_slots s ON s.company_id=? AND s.provider='google' AND s.vec IS NOT NULL AND s.kind="
    jo, jg = pairs('SELECT v.embedding_vec o, s.vec g FROM mandate_vectors v JOIN mandates m ON m.id=v.mandate_id ' + slot +
                   "'job' AND s.ref_id=v.mandate_id WHERE m.owner_id=? AND v.embedding_vec IS NOT NULL ORDER BY v.mandate_id DESC LIMIT 60", (co, co))
    po, pg = pairs('SELECT c.embedding_vec o, s.vec g FROM candidates c ' + slot +
                   "'person' AND s.ref_id=c.id WHERE c.owner_id=? AND c.embedding_vec IS NOT NULL ORDER BY c.id DESC LIMIT 1500", (co, co))
    if jo is None or po is None or len(po) < 30 or jo.shape[1] != po.shape[1]:
        return 1.0, 0.0
    so, sg = jo @ po.T, jg @ pg.T
    old, new = float(so.std(axis=1).mean()), float(sg.std(axis=1).mean())
    if new < 1e-6 or old < 1e-6:
        return 1.0, 0.0
    gain = min(5.0, max(0.2, old / new))
    return round(gain, 5), round(float(so.mean()) - gain * float(sg.mean()), 5)


# ── swap ──────────────────────────────────────────────────────────────────
def _tidy(conn, co):
    """Forget the stored vectors of people and jobs that were deleted."""
    conn.execute("DELETE FROM embed_slots WHERE company_id=? AND kind='person' AND ref_id NOT IN (SELECT id FROM candidates WHERE owner_id=?)", (co, co))
    conn.execute("DELETE FROM embed_slots WHERE company_id=? AND kind='job' AND ref_id NOT IN (SELECT id FROM mandates WHERE owner_id=?)", (co, co))
    conn.commit()


def _put_away(conn, co, frm, kind, ref, vec, model, version, at, h=''):
    conn.execute('INSERT OR REPLACE INTO embed_slots (company_id,provider,kind,ref_id,vec,model,text_version,created_at,text_hash) VALUES (?,?,?,?,?,?,?,?,?)',
                 (co, frm, kind, ref, vec, model or '', version or '', at or '', h))


def _take(conn, co, to, kind, ref):
    r = conn.execute('SELECT * FROM embed_slots WHERE company_id=? AND provider=? AND kind=? AND ref_id=?', (co, to, kind, ref)).fetchone()
    if r:
        conn.execute('DELETE FROM embed_slots WHERE id=?', (r['id'],))
    return r


def _swap_people(core, conn, co, to):
    """One batch; the number of people handled."""
    frm = 'old' if to == 'google' else 'google'
    # very old rows may have the numbers only as text
    here = "COALESCE(embedding_model,'')%s?" % ('<>' if to == 'google' else '=')          # rows still on the other provider
    rows = conn.execute('SELECT id, embedding_vec, embedding_model, embedding_text_version, embedded_at, embedding_status, '
                        'CASE WHEN embedding_vec IS NULL THEN embedding END AS numbers FROM candidates '
                        'WHERE owner_id=? AND ' + here + ' ORDER BY id LIMIT ?', (co, MODEL, SWAP)).fetchall()
    for r in rows:
        vec = r['embedding_vec']
        if not vec and len(r['numbers'] or '') > 20:
            try:
                vec = core._vec_to_blob(json.loads(r['numbers']))
            except ValueError:
                pass
        if vec or (frm == 'google' and r['embedding_status'] == 'missing'):       # nothing to read is a result too
            _put_away(conn, co, frm, 'person', r['id'], vec, r['embedding_model'], r['embedding_text_version'], r['embedded_at'])
        s = _take(conn, co, to, 'person', r['id'])
        model = MODEL if to == 'google' else (s['model'] if s and s['model'] and s['model'] != MODEL else core.EMBEDDING_MODEL)
        if s and s['vec']:
            conn.execute("UPDATE candidates SET embedding=?, embedding_vec=?, embedding_text=CASE WHEN ?<>'' THEN ? ELSE embedding_text END, "
                         "embedded_at=?, embedding_model=?, embedding_dimension=?, embedding_status='completed', embedding_error='', "
                         'embedding_text_version=? WHERE id=?',
                         (STORED, s['vec'], s['text'] or '', s['text'] or '', s['created_at'], model, len(s['vec']) // 4, s['text_version'], r['id']))
        elif s:                                        # nothing to read in this profile
            conn.execute("UPDATE candidates SET embedding='[]', embedding_vec=NULL, embedding_model=?, embedding_dimension=0, "
                         "embedding_status='missing' WHERE id=?", (model, r['id']))
        else:                                          # added later: the background worker reads it
            conn.execute("UPDATE candidates SET embedding='', embedding_vec=NULL, embedding_model=?, embedding_dimension=0, "
                         "embedding_status='pending', embedding_error='' WHERE id=?", (model, r['id']))
    conn.commit()
    return len(rows)


def _swap_jobs(core, conn, co, to):
    frm = 'old' if to == 'google' else 'google'
    n = 0
    for m in conn.execute('SELECT * FROM mandates WHERE owner_id=?', (co,)).fetchall():
        v = conn.execute('SELECT * FROM mandate_vectors WHERE mandate_id=?', (m['id'],)).fetchone()
        if v and v['embedding_vec'] and ((v['embedding_model'] == MODEL) == (to == 'google')):
            continue
        if v and v['embedding_vec']:
            _put_away(conn, co, frm, 'job', m['id'], v['embedding_vec'], v['embedding_model'], v['embedding_text_version'], v['embedded_at'],
                      text_hash('job' + job_text(core, m)) if frm == 'google' and v['status'] == 'completed' else '')
        elif frm == 'google' and len(job_text(core, m)) < 20:
            _put_away(conn, co, frm, 'job', m['id'], None, MODEL, '', core.ts())
        s = _take(conn, co, to, 'job', m['id'])
        if s and to == 'google' and s['text_hash'] != text_hash('job' + job_text(core, m)):
            s = None                                   # the JD was changed after the build
        if s and s['vec']:
            if not v:
                conn.execute('INSERT OR IGNORE INTO mandate_vectors (mandate_id) VALUES (?)', (m['id'],))
            conn.execute("UPDATE mandate_vectors SET embedding_vec=?, embedding_model=?, embedding_dimension=?, embedding_text_version=?, "
                         "status='completed', embedded_at=? WHERE mandate_id=?",
                         (s['vec'], s['model'] or core.EMBEDDING_MODEL, len(s['vec']) // 4, s['text_version'], s['created_at'], m['id']))
            n += 1
        elif v and v['embedding_vec']:                 # read again by the background worker
            conn.execute("UPDATE mandate_vectors SET embedding_vec=NULL, status='pending' WHERE mandate_id=?", (m['id'],))
            n += 1
        conn.commit()
    return n


def _wake_queue(core, conn, co):
    """Going to Google: jobs that waited for the old account are not needed any more,
    except for people whose profile changed after Google read it."""
    mine = 'candidate_id IN (SELECT id FROM candidates WHERE owner_id=?)'
    newer = ("EXISTS (SELECT 1 FROM embed_slots s WHERE s.company_id=? AND s.provider='google' AND s.kind='person' "
             'AND s.ref_id=embedding_jobs.candidate_id AND s.created_at<embedding_jobs.created_at)')
    conn.execute("UPDATE embedding_jobs SET status='cancelled', last_error='moved to Google AI', completed_at=? "
                 "WHERE status IN ('pending','retrying','failed') AND " + mine + ' AND NOT ' + newer, (core.ts(), co, co))
    conn.execute("UPDATE embedding_jobs SET status='pending', retry_count=0, next_attempt_at=? WHERE status='retrying' AND " + mine, (core.ts(), co))
    conn.commit()


def _forget_searches(core):
    try:
        with core._SEARCH_CACHE_LOCK:
            core._SEARCH_CACHE.clear()
    except Exception:
        pass


def _swap(core, co, to):
    """Safe to stop and run again at any point."""
    conn = get_db()
    try:
        if state(co)['provider'] != to:
            _set(conn, co, provider=to)                # from now on every new vector comes from the new provider
            if to == 'google':
                _wake_queue(core, conn, co)
        for again in (False, True):
            if again:
                time.sleep(SETTLE)                     # a call that started before the switch may have been stored late
            _swap_jobs(core, conn, co, to)
            while _swap_people(core, conn, co, to):
                time.sleep(0.05)                       # let others write
            _forget_searches(core)
            if not again:
                _set(conn, co, job='settle', error='')
        conn.execute('DELETE FROM embed_slots WHERE company_id=? AND provider=?', (co, to))     # left over: the live one is newer
        _tidy(conn, co)
        _set(conn, co, job='')
    finally:
        conn.close()


# ── background thread ─────────────────────────────────────────────────────
def run(co):
    """Do the waiting work of one company."""
    core = _core()
    with core.tenant_pin(co):
        try:
            s = state(co)
            if s['job'] == 'build':
                _build(core, co)
            elif s['job'] in ('google', 'old'):
                _swap(core, co, s['job'])
            elif s['job'] == 'settle':
                _swap(core, co, s['provider'])
        except Exception as e:
            _stop(co, 'Stopped: %s: %s. Press the button again to go on.' % (type(e).__name__, str(e)[:200]))


_lock = threading.Lock()
_thread = None


def _loop(wait):
    global _thread
    time.sleep(wait)
    while True:
        with _lock:
            conn = get_db()
            try:
                r = conn.execute("SELECT company_id FROM embed_switch WHERE job<>'' ORDER BY updated_at LIMIT 1").fetchone()
            except Exception:
                r = None
            finally:
                conn.close()
            if not r:
                _thread = None
                return
        run(r['company_id'])


def kick(wait=0):
    global _thread
    if 'pytest' in sys.modules or os.environ.get('HIRELAB_NO_WORKERS'):
        return
    with _lock:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_loop, args=(wait,), daemon=True)
            _thread.start()


kick(30)                              # after a restart: go on with what was running


# ── page ──────────────────────────────────────────────────────────────────
def guard():
    if (current_user() or {}).get('role') != 'admin':
        return jsonify({'error': 'Only the main admin can use this page.'}), 403


def _view(conn, co):
    s = state(co)
    one = lambda sql, *a: conn.execute(sql, a).fetchone()[0]
    on = s['provider'] == 'google'
    people = one('SELECT COUNT(*) FROM candidates WHERE owner_id=?', co)
    jobs = one('SELECT COUNT(*) FROM mandates WHERE owner_id=?', co)
    live = one('SELECT COUNT(*) FROM candidates WHERE owner_id=? AND embedding_vec IS NOT NULL', co)
    read = lambda kind: one("SELECT COUNT(*) FROM embed_slots WHERE company_id=? AND provider='google' AND kind=?", co, kind)
    out = {'provider': s['provider'], 'job': s['job'], 'error': s['error'] or '', 'people': people, 'jobs': jobs, 'with_score': live,
           'tokens': s['tokens'] or 0, 'usd': round((s['tokens'] or 0) * USD_PER_M / 1e6, 4)}
    if on:
        out['google_now'] = one('SELECT COUNT(*) FROM candidates WHERE owner_id=? AND embedding_vec IS NOT NULL AND embedding_model=?', co, MODEL)
        out['old_saved'] = one("SELECT COUNT(*) FROM embed_slots WHERE company_id=? AND provider='old' AND kind='person'", co)
        return out
    done = read('person')
    avg = conn.execute("SELECT AVG(tokens) FROM embed_slots WHERE company_id=? AND provider='google' AND kind='person' AND tokens>0", (co,)).fetchone()[0]
    if not avg:
        avg = conn.execute("SELECT AVG(tokens) FROM embed_trial_vecs WHERE company_id=? AND kind='person'", (co,)).fetchone()[0] or 1500
    left, jobs_left = max(0, people - done), max(0, jobs - read('job'))
    # a few added since the build do not block the switch: the background worker reads them
    out.update(done=done, left=left, jobs_left=jobs_left, usd_left=round((left * avg + jobs_left * 1500) * USD_PER_M / 1e6, 2),
               can_switch=people > 0 and done > 0 and jobs_left <= max(3, jobs // 20) and left <= max(10, people // 100))
    return out


@bp.route('/api/admin/google-ai', methods=['GET'])
@login_required
def show():
    """Google AI switch: which AI makes the match score, progress of the Google build and its cost. Changes nothing."""
    no = guard()
    if no:
        return no
    co = effective_company_id()
    conn = get_db()
    try:
        c = conn.execute('SELECT name FROM companies WHERE id=?', (co,)).fetchone()
        return jsonify({'ok': True, 'company': c['name'] if c else '', 'key_set': bool(_core().get_setting('gemini_api_key', '')), **_view(conn, co)})
    finally:
        conn.close()


@bp.route('/api/admin/google-ai', methods=['POST'])
@login_required
def act():
    """{"do": "build" | "stop" | "google" | "old"}"""
    no = guard()
    if no:
        return no
    do, co = (request.get_json(silent=True) or {}).get('do'), effective_company_id()
    if do not in ('build', 'stop', 'google', 'old'):
        return jsonify({'error': 'Unknown action'}), 400
    conn = get_db()
    try:
        v = _view(conn, co)
        if do == 'stop':
            if v['job'] == 'build':
                _set(conn, co, job='')
        elif v['job']:
            return jsonify({'error': 'Work is still running. Wait until it is finished.'}), 409
        elif do == 'old':
            if v['provider'] != 'google':
                return jsonify({'error': 'The old AI is already in use.'}), 400
            _set(conn, co, job='old', error='')
        else:
            if not _core().get_setting('gemini_api_key', ''):
                return jsonify({'error': 'No Gemini key is set. Add it in Settings first.'}), 400
            if do == 'google' and v['provider'] == 'google' and not v['error']:
                return jsonify({'error': 'Google AI is already in use.'}), 400
            if do == 'build' and v['provider'] == 'google':
                return jsonify({'error': 'Google AI is already in use.'}), 400
            if do == 'google' and v['provider'] != 'google' and not v['can_switch']:
                return jsonify({'error': 'Google has not read everybody yet. Finish that first.'}), 400
            _set(conn, co, job=do, error='')
        log_activity('google_ai', {'build': 'Started reading profiles with Google AI', 'stop': 'Paused reading profiles with Google AI',
                                   'google': 'Switched the match AI to Google', 'old': 'Switched the match AI back to the old one'}[do])
        kick()
        return jsonify({'ok': True, **_view(conn, co)})
    finally:
        conn.close()


_PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Google AI</title><style>
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#F5F6F8;color:#101828;margin:0;padding:24px;font-size:14px;line-height:1.5}
.wrap{max-width:760px;margin:0 auto}.card{background:#fff;border:1px solid #E4E7EC;border-radius:12px;padding:18px;margin-bottom:14px}
h1{font-size:21px;margin:0 0 4px}h2{font-size:16px;margin:0 0 6px}.muted{color:#667085;font-size:13px}
button{border:0;border-radius:8px;padding:10px 16px;font-weight:600;font-size:14px;cursor:pointer;background:#F2F4F7;color:#344054;margin-top:12px}
button.main{background:#0f766e;color:#fff}button:disabled{opacity:.45;cursor:default}button:focus-visible{outline:2px solid #0f766e;outline-offset:2px}
.now{display:inline-block;font-weight:600;border-radius:6px;padding:2px 9px;background:#F2F4F7}.now.g{background:#D1FADF;color:#05603A}
.bar{height:10px;background:#F2F4F7;border-radius:5px;overflow:hidden;margin:10px 0}.bar i{display:block;height:100%;background:#0f766e}.err{color:#B42318}
@media(max-width:600px){body{padding:14px}}
</style></head><body><div class="wrap"><h1>Google AI</h1><div class="muted" id="sub">The AI part of the match score and AI search.</div><br>
<div id="out"><div class="card">Loading&hellip;</div></div></div><script>
var D=null,T=0,$=function(i){return document.getElementById(i);};
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
function num(n){return Number(n||0).toLocaleString('en-IN');}
function usd(n){return n<0.01?'under 1 cent':'$'+Number(n).toFixed(2);}
async function api(b){var r=await fetch('/api/admin/google-ai',{method:b?'POST':'GET',credentials:'include',headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):undefined});
  var d={};try{d=await r.json();}catch(e){}if(!r.ok||!d.ok)throw new Error(d.error||('The server answered '+r.status));return d;}
async function load(){clearTimeout(T);try{D=Object.assign(D||{},await api());draw();}catch(e){if(!D)$('out').innerHTML='<div class="card err">'+esc(e.message)+'</div>';}
  if(!D||D.job)T=setTimeout(load,4000);}
function draw(){
  $('sub').innerHTML='Workspace: <b>'+esc(D.company)+'</b>. The AI part of the match score and AI search.';
  var g=D.provider==='google',h='<div class="card"><h2>In use now: <span class="now '+(g?'g':'')+'">'+(g?'Google':'Old AI (Jina)')+'</span></h2>'
    +'<div>'+num(D.with_score)+' of '+num(D.people)+' people have an AI score.</div>'+(D.error?'<p class="err" role="alert">'+esc(D.error)+'</p>':'')+'</div>';
  if(D.job==='google'||D.job==='old')h+='<div class="card"><h2>Switching&hellip;</h2><div class="muted" role="status">This takes about a minute. You can close this page.</div></div>';
  else if(g)h+='<div class="card"><h2>Google is in use</h2><div>New people and new JDs are read by Google automatically.</div>'
    +(D.people>D.with_score?'<div class="muted">'+num(D.people-D.with_score)+' people without a score are being read, or their profile has too little text.</div>':'')
    +'<div class="muted" style="margin-top:8px">The old scores of '+num(D.old_saved)+' people are kept.</div><button onclick="go(\'old\')"'+(D.job?' disabled':'')+'>Go back to the old AI</button></div>';
  else if(!D.key_set)h+='<div class="card"><b>No Gemini key is set in this workspace.</b><div class="muted">Add it in Settings first.</div></div>';
  else h+=steps();
  $('out').innerHTML=h+'<div id="e" class="err" role="alert"></div>';
}
function steps(){
  var run=D.job==='build',t=D.people+D.jobs,d=t-D.left-D.jobs_left,fin=D.can_switch&&!run;
  var h='<div class="card"><h2>Step 1: Google reads everybody</h2>';
  if(d>0||run)h+='<div class="bar"><i style="width:'+(t?Math.floor(d*100/t):0)+'%"></i></div><div role="status">'+num(D.people-D.left)+' of '+num(D.people)+' people and '+num(D.jobs-D.jobs_left)+' of '+num(D.jobs)+' JDs read. Cost so far: '+usd(D.usd)+'</div>';
  if(run)h+='<div class="muted">You can close this page; it goes on by itself.</div><button onclick="go(\'stop\')">Pause</button>';
  else if(D.left||D.jobs_left)h+='<div style="margin-top:6px">Left: '+num(D.left)+' people and '+num(D.jobs_left)+' JDs, about <b>'+usd(D.usd_left)+'</b>.</div>'
    +'<div class="muted">Google gets work details, CV text and JDs. Name, phone, email and links are removed first; other private details written inside a CV can remain. Matching does not change in this step.</div>'
    +'<button class="'+(fin?'':'main')+'" onclick="go(\'build\')">'+(d>0?'Continue reading':'Start reading')+'</button>';
  else h+='<div class="muted">Finished.</div>';
  return h+'</div><div class="card"><h2>Step 2: Switch to Google</h2><div class="muted">'+(fin?'Matching and AI search will use Google. The old scores are kept, so you can go back.':'Opens when step 1 is finished.')+'</div>'
    +'<button class="main" onclick="go(\'google\')"'+(fin?'':' disabled')+'>Switch to Google</button></div>';
}
var ASK={google:'Switch matching and AI search of this workspace to Google?',old:'Go back to the old AI? People added since the switch will have no AI score until the old account has balance.'};
async function go(x){if(ASK[x]&&!confirm(ASK[x]))return;document.querySelectorAll('button').forEach(function(b){b.disabled=true;});
  try{D=Object.assign(D,await api({do:x}));draw();}catch(e){draw();$('e').textContent=e.message;}clearTimeout(T);T=setTimeout(load,2000);}
load();
</script></body></html>'''


@bp.route('/admin/google-ai', methods=['GET'])
def page():
    if not current_user():
        return redirect('/login')
    if guard():
        return Response('Only the main admin can open this page.', status=403)
    return Response(_PAGE, mimetype='text/html')
