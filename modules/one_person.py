"""
RecruitOS — One person = one profile + one CV  (Dec 2026)

A candidates row is a person ON one job (its own stage and history); the rows of
one person are linked by candidates.copied_from (modules/matching.py). Every way
of adding a candidate goes through here, so a known person is never added twice:

  absorb()        known by e-mail, phone, LinkedIn or Naukri link, anywhere in the
                  company's database -> the profile they already have is updated on
                  every job, and they are put on the target job as well
  update_person() newest facts win; a blank NEVER wipes what is known. What changed
                  (with the old value) is written to the journey.
                  mode 'linkedin': only current company / title / location and the
                  job history; CV, contact, CTC and skills are kept (blanks filled)
  store_cv()      the newest CV is the person's CV on every job; the older file is
                  kept under "Old CVs"
  after_insert()  a new row that is only MAYBE a known person (same phone or e-mail but
                  another name, or same name + company without contact details) is not merged:
                  the profile asks "Is this the same person?"

  GET  /api/candidates/<id>/old-cvs        older CV files of this person
  GET  /api/candidates/<id>/same-person    open "same person?" questions
  POST /api/candidates/<id>/same-person    {other_id, same: true|false}

Freelancers only ever touch their own row on their own job (freelancer rules in
server.py stay as they were).
"""

import hashlib
import json
import os
import re

from flask import Blueprint, request, jsonify

from modules.shared import get_db, ts, effective_company_id, real_user_id, login_required, _core
from modules import register_migration

bp = Blueprint('one_person', __name__, url_prefix='/api')

TEXT = ('name', 'company', 'designation', 'location', 'preferred_location', 'phone', 'email', 'qualification',
        'specialization', 'career_summary', 'industry_background', 'linkedin_url', 'ai_insight_cv')
NUMS = ('experience', 'ctc_current', 'ctc_expected', 'notice_period')
LISTS = ('key_skills', 'secondary_skills')
LINKEDIN_WINS = ('company', 'designation', 'location', 'linkedin_url')
LABEL = {'name': 'Name', 'company': 'Company', 'designation': 'Designation', 'location': 'Location', 'phone': 'Phone',
         'email': 'E-mail', 'experience': 'Experience', 'ctc_current': 'Current CTC', 'ctc_expected': 'Expected CTC',
         'notice_period': 'Notice period', 'preferred_location': 'Preferred location', 'qualification': 'Qualification'}
_LI = re.compile(r'linkedin\.com/in/([^/?#\s]+)', re.I)


@register_migration
def migrate(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS candidate_old_cvs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL,
        candidate_id INTEGER NOT NULL,
        cv_path TEXT NOT NULL,
        cv_original_name TEXT DEFAULT '',
        replaced_at TEXT DEFAULT '',
        replaced_by INTEGER DEFAULT 0)''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_old_cvs_cand ON candidate_old_cvs(candidate_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_old_cvs_path ON candidate_old_cvs(cv_path)')
    conn.execute('''CREATE TABLE IF NOT EXISTS candidate_same_checks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL,
        candidate_id INTEGER NOT NULL,          -- the newer record
        other_id INTEGER NOT NULL,              -- the record it may be the same person as
        reason TEXT DEFAULT '',                 -- phone | email | name_company
        status TEXT DEFAULT 'open',             -- open | same | different
        decided_by INTEGER DEFAULT 0,
        created_at TEXT DEFAULT '',
        decided_at TEXT DEFAULT '',
        UNIQUE(candidate_id, other_id))''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_same_checks_other ON candidate_same_checks(other_id)')


# ══════════════════════════════════════════════════════════════════════════
#  Who is this?
# ══════════════════════════════════════════════════════════════════════════
def _p10(v):
    d = _core()._wa_norm_phone10(str(v or ''))
    return d if len(d) == 10 else ''


def _em(v):
    v = str(v or '').strip().lower()
    return v if '@' in v else ''


def _slug(v):
    m = _LI.search(str(v or ''))
    return m.group(1).lower().rstrip('/') if m else ''


def _root(r):
    return int(r['copied_from'] or 0) or int(r['id'])


def _names_ok(a, b):
    from modules.naukri_screen import names_compatible
    return names_compatible(a, b)


def _with_links(conn, co, rows):
    """These rows plus every other row of the same person (all their jobs)."""
    roots = sorted({_root(r) for r in rows})
    if not roots:
        return []
    q = ','.join('?' * len(roots))
    return conn.execute('SELECT * FROM candidates WHERE owner_id=? AND (id IN (%s) OR copied_from IN (%s)) '
                        'ORDER BY COALESCE(updated_at,\'\') DESC, id DESC' % (q, q), [co] + roots + roots).fetchall()


def _freelancer():
    from modules.freelancer import _is_freelancer
    try:
        return bool(_is_freelancer())
    except Exception:                                    # public form / background thread: nobody is signed in
        return False


def _own_rows(conn, co, cid):
    """The rows this user's change reaches: the whole person, or for a freelancer their row only."""
    return [r for r in records(conn, co, cid) if r['id'] == cid or not _freelancer()]


def records(conn, co, cid):
    r = conn.execute('SELECT id, copied_from FROM candidates WHERE id=? AND owner_id=?', (cid, co)).fetchone()
    return _with_links(conn, co, [r]) if r else []


def find(conn, co, name='', email='', phone='', linkedin='', naukri_ref='', skip=0):
    """(sure, maybe): the person's rows (all jobs), and [(row, 'phone'|'email')] that
    share ONE contact but have a clearly different name (a family or consultant's
    number / mailbox). Phone and e-mail both the same is certain, whatever the name."""
    em, ph, sl, ref = _em(email), _p10(phone), _slug(linkedin), str(naukri_ref or '').strip()
    sure, maybe = {}, {}
    if em:
        for r in conn.execute("SELECT * FROM candidates WHERE owner_id=? AND LOWER(TRIM(COALESCE(email,'')))=?", (co, em)):
            if _names_ok(name, r['name']) or (ph and _p10(r['phone']) == ph):
                sure[r['id']] = r
            else:
                maybe[r['id']] = (r, 'email')
    if sl:
        for r in conn.execute("SELECT * FROM candidates WHERE owner_id=? AND LOWER(COALESCE(linkedin_url,'')) LIKE ?",
                              (co, '%linkedin.com/in/' + sl.replace('%', '') + '%')):
            if _slug(r['linkedin_url']) == sl:
                sure[r['id']] = r
    if ref:
        for r in conn.execute('SELECT * FROM candidates WHERE owner_id=? AND naukri_ref=?', (co, ref)):
            if _names_ok(name, r['name']):
                sure[r['id']] = r
    if ph:
        for r in conn.execute("SELECT * FROM candidates WHERE owner_id=? AND COALESCE(phone,'') LIKE ?",
                              (co, '%' + ph[-4:] + '%')):
            if _p10(r['phone']) == ph and r['id'] not in sure:
                if _names_ok(name, r['name']):
                    sure[r['id']] = r
                else:
                    maybe[r['id']] = (r, 'phone')
    for i in [skip] + list(sure):
        maybe.pop(i, None)
    sure.pop(skip, None)
    return _with_links(conn, co, sure.values()), list(maybe.values())


def _corp(v):
    from modules.naukri_screen import _seq, _CORP_TAIL
    w = [x for x in _seq(v) if x not in _CORP_TAIL]
    return ' '.join(w)


def _maybe_by_name(conn, co, row):
    """Same name and a shared employer, where nothing contradicts it (LinkedIn
    profiles usually carry no phone or e-mail)."""
    from modules.naukri_screen import norm_name
    nn = norm_name(row['name'])
    words = sorted(nn.split(), key=len, reverse=True)
    if len(words) < 2:
        return []

    def firms(r):
        f = {_corp(r['company'])} | {_corp(w['company']) for w in conn.execute(
            'SELECT company FROM work_history WHERE candidate_id=?', (r['id'],))}
        return {x for x in f if len(x) > 2}

    mine, out = None, []
    for r in conn.execute('SELECT * FROM candidates WHERE owner_id=? AND id!=? AND LOWER(name) LIKE ?',
                          (co, row['id'], '%' + words[0] + '%')).fetchall():
        if _root(r) == _root(row) or norm_name(r['name']) != nn:
            continue
        a, b = _em(row['email']), _em(r['email'])
        c, d = _p10(row['phone']), _p10(r['phone'])
        e, f = _slug(row['linkedin_url']), _slug(r['linkedin_url'])
        if (a and b and a != b) or (c and d and c != d) or (e and f and e != f):
            continue                                     # both known and different: another person
        mine = firms(row) if mine is None else mine
        if mine & firms(r):
            out.append(r)
    return out


def link(conn, co, rows):
    """Make these rows (and everything linked to them) one person."""
    rows = _with_links(conn, co, rows)
    if len({_root(r) for r in rows}) < 2:
        return rows
    root = min(int(r['id']) for r in rows)
    for r in rows:
        conn.execute('UPDATE candidates SET copied_from=? WHERE id=?', (0 if r['id'] == root else root, r['id']))
    return _with_links(conn, co, [{'id': root, 'copied_from': 0}])


def after_insert(conn, cid):
    """A row was just created: link it to the person if that is certain, and ask
    the recruiter if it is only likely. Returns the person's root id or None."""
    r = conn.execute('SELECT * FROM candidates WHERE id=?', (cid,)).fetchone()
    if not r:
        return None
    co, root = int(r['owner_id'] or 0), int(r['copied_from'] or 0)
    ref = r['naukri_ref'] if 'naukri_ref' in r.keys() else ''
    sure, maybe = find(conn, co, r['name'], r['email'], r['phone'], r['linkedin_url'], ref, skip=cid)
    if sure and not root:
        link(conn, co, list(sure) + [r])
        root = _root(conn.execute('SELECT id, copied_from FROM candidates WHERE id=?', (cid,)).fetchone())
    asks = list(maybe)
    if not sure:
        asks += [(m, 'name_company') for m in _maybe_by_name(conn, co, r)]
    seen = {root or cid}
    for m, why in asks:
        if _root(m) in seen:
            continue                                     # one question per person, not per job
        seen.add(_root(m))
        conn.execute('INSERT OR IGNORE INTO candidate_same_checks (company_id, candidate_id, other_id, reason, created_at) '
                     'VALUES (?,?,?,?,?)', (co, cid, m['id'], why, ts()))
    from modules.sa_links import note_cv
    note_cv(conn, cid)                                   # which Naukri card did this CV come from? (compared later)
    return root or None


# ══════════════════════════════════════════════════════════════════════════
#  Update the one profile
# ══════════════════════════════════════════════════════════════════════════
def _jlist(v):
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except Exception:
            v = v.split(',')
    if not isinstance(v, (list, tuple)):
        return []
    return [str(x).strip() for x in v if str(x or '').strip()]


def _clean(f):
    out = {}
    for k in TEXT:
        v = f.get(k)
        v = '' if v is None else str(v).strip()
        if v and v.lower() not in ('null', 'none', 'n/a', 'na', '-', 'unknown'):
            out[k] = v
    for k in NUMS:
        try:
            v = float(str(f.get(k) or 0).replace(',', ''))
        except ValueError:
            v = 0
        if v > 0:
            out[k] = int(v) if k == 'notice_period' else v
    for k in LISTS:
        v = _jlist(f.get(k))
        if v:
            out[k] = json.dumps(v)
    g = _core().norm_gender(f.get('gender'))
    if g:
        out['gender'] = g
    ref = str(f.get('naukri_ref') or '').strip()[:120]
    if ref:
        out['naukri_ref'] = ref
    return out


def _blank(v):
    return v in (None, '', 0, 0.0, '0', '[]')


def _same(k, a, b):
    if k == 'phone':
        return bool(_p10(a)) and _p10(a) == _p10(b)
    if k in NUMS:
        try:
            return float(a or 0) == float(b or 0)
        except (TypeError, ValueError):
            return False
    return str(a or '').strip().lower() == str(b or '').strip().lower()


def _show(k, v):
    return '%g' % float(v) if k in NUMS else str(v)


def _wh_rows(conn, cid):
    return [dict(w) for w in conn.execute(
        'SELECT company, designation, start_date, end_date, is_current, description FROM work_history '
        'WHERE candidate_id=? ORDER BY is_current DESC, sort_order, id', (cid,))]


def _year(v):
    m = re.search(r'(19|20)\d\d', str(v or ''))
    return m.group(0) if m else ''


def merge_history(old, new):
    """LinkedIn's jobs added to the known ones: a job already there keeps its CV
    details and only gets missing dates; the current job follows LinkedIn."""
    left, out = [dict(o) for o in old], []

    def same_job(o, n):
        if not _corp(n.get('company')) or _corp(o.get('company')) != _corp(n.get('company')):
            return False
        return _same('d', o.get('designation'), n.get('designation')) or \
            (_year(o.get('start_date')) and _year(o.get('start_date')) == _year(n.get('start_date')))
    for n in new:
        o = next((x for x in left if same_job(x, n)), None)
        if not o:
            out.append(dict(n))
            continue
        left.remove(o)
        for k in ('designation', 'start_date', 'end_date', 'description'):
            o[k] = o.get(k) or n.get(k) or ''
        o['is_current'] = 1 if n.get('is_current') else 0
        if o['is_current']:
            o['end_date'] = ''
        elif n.get('end_date'):
            o['end_date'] = n['end_date']
        out.append(o)
    if any(n.get('is_current') for n in new):
        for o in left:
            o['is_current'] = 0
    return sorted(out + left, key=lambda w: 0 if w.get('is_current') else 1)


def update_person(conn, co, cid, fields, source='', mode='latest', keep=()):
    """Write `fields` on every row of the person. Returns the labels that changed.
    mode 'latest'   newest wins, blanks ignored; `keep` = only fill these when empty
         'linkedin' only LINKEDIN_WINS win, everything else only fills blanks
         'fill'     only fills blanks"""
    core = _core()
    rows = _own_rows(conn, co, cid)
    if not rows:
        return []
    f = _clean(fields)
    best = {}                                            # what is known today, over all their rows
    for r in rows:                                       # newest first
        for k in f:
            if k in r.keys() and _blank(best.get(k)):
                best[k] = r[k]
    changed, notes, put = [], [], {}
    for k, v in f.items():
        if k not in rows[0].keys():
            continue
        cur = best.get(k)
        wins = (mode == 'latest' and k not in keep) or (mode == 'linkedin' and k in LINKEDIN_WINS)
        if k == 'name' and len(v) < len(str(cur or '')):
            wins = False                                 # "Rahul S" never replaces "Rahul Sharma"
        if not _blank(cur) and (_same(k, cur, v) or not wins):
            v = cur
        elif not _blank(cur):
            changed.append(LABEL.get(k, k))
            if k in LABEL:
                notes.append('%s: %s → %s' % (LABEL[k], _show(k, cur), _show(k, v)))
        put[k] = v
    now, touched = ts(), []
    for r in rows:
        mine = {k: v for k, v in put.items() if r[k] != v}
        if mine:
            conn.execute('UPDATE candidates SET ' + ', '.join(k + '=?' for k in mine) + ', updated_at=? WHERE id=?',
                         list(mine.values()) + [now, r['id']])
            touched.append(r['id'])
        if mode == 'latest':
            core.save_sales_profile(conn, r['id'], fields)
    wh = [w for w in (fields.get('work_history') or []) if isinstance(w, dict) and (w.get('company') or w.get('designation'))]
    if wh:
        known = next((h for h in (_wh_rows(conn, r['id']) for r in rows) if h), [])
        final = wh if mode == 'latest' or not known else merge_history(known, wh) if mode == 'linkedin' else known
        for r in rows:
            core._save_wh_for(conn, r['id'], final)
    if notes:
        conn.execute('INSERT INTO candidate_events (candidate_id, event_type, detail, created_at) VALUES (?,?,?,?)',
                     (cid, 'edit', 'Profile updated' + (' from ' + source if source else '') + ' — ' + ' · '.join(notes), now))
    if touched or wh:
        for r in rows:
            core.queue_embedding_job(r['id'], conn)
    return changed


# ══════════════════════════════════════════════════════════════════════════
#  Known person -> same profile, on this job too
# ══════════════════════════════════════════════════════════════════════════
def absorb(conn, co, fields, mid, central_mid, source, note, mode='latest', keep=()):
    """None when nobody certain matches (the caller then creates a new row), else
      {'id', 'mandate_id', 'how', 'also': [other rows]} with how =
        'here'   they were already on this job / in this pool
        'moved'  they came out of the Central Database onto this job
        'copied' they are on another job and now on this one too
        'kept'   asked for the Central Database, but they already are on a job
    `central_mid` must be resolved BEFORE any write (it may open its own connection).
    The caller commits."""
    from modules.matching import place_in_job, load_src
    sure, _maybe = find(conn, co, fields.get('name'), fields.get('email'), fields.get('phone'),
                        fields.get('linkedin_url'), fields.get('naukri_ref'))
    mid, central_mid = int(mid), int(central_mid or 0)
    if _freelancer():                                    # a freelancer never gets a profile from another job
        sure = [r for r in sure if int(r['mandate_id'] or 0) == mid]
    if not sure:
        return None
    rows = sure if _freelancer() else link(conn, co, sure)
    here = next((r for r in rows if int(r['mandate_id'] or 0) == mid), None)
    if here:
        cid, how = int(here['id']), 'here'
    elif mid == central_mid:
        cid, how = int(rows[0]['id']), 'kept'
    else:
        pool = next((r for r in rows if int(r['mandate_id'] or 0) == central_mid), None)
        src = load_src(conn, co, (pool or rows[0])['id'])
        # empty key sets: the check "already on this job" was made above, by person
        how, cid = place_in_job(conn, src, mid, note, central_mid, set(), set())
    update_person(conn, co, cid, fields, source, mode, keep)
    from modules.sa_links import note_cv
    note_cv(conn, cid, source)
    row = conn.execute('SELECT mandate_id FROM candidates WHERE id=?', (cid,)).fetchone()
    also = [r for r in records(conn, co, cid) if r['id'] != cid and int(r['mandate_id'] or 0) != central_mid]
    return {'id': int(cid), 'mandate_id': int(row['mandate_id'] or 0), 'how': how, 'also': also}


def visible_jobs(conn, rows):
    """'Role @ Client' of the rows this user may see (never names a hidden job)."""
    from modules.access import can_see_candidate
    out = []
    for r in rows:
        if can_see_candidate(conn, r['id']):
            m = conn.execute('SELECT role, client FROM mandates WHERE id=?', (r['mandate_id'],)).fetchone()
            if m:
                out.append((m['role'] or 'Job') + (' @ ' + m['client'] if m['client'] else ''))
    return out


def say(how, jobs=()):
    """One plain sentence about what happened to a known person."""
    t = {'here': 'Already here: the profile was updated. Stage, notes and journey are kept.',
         'moved': 'Already in the Central Database: moved onto this job and the profile was updated.',
         'copied': 'Already in your database: the profile was updated and now shows on this job too.',
         'kept': 'Already in your database on a job: the profile was updated, no second copy was made.'}[how]
    return t + (' Also on: ' + ', '.join(jobs) + '.' if jobs else '')


# ══════════════════════════════════════════════════════════════════════════
#  One CV, older ones kept
# ══════════════════════════════════════════════════════════════════════════
def _hash(path):
    try:
        with open(path, 'rb') as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return ''


def store_cv(conn, co, cid, fname, original):
    """`fname` (already in CV_DIR) becomes the person's CV on every job. Files it
    replaces move to "Old CVs"; the very same file uploaded again is not kept twice."""
    core = _core()
    rows, now = _own_rows(conn, co, cid), ts()
    if not rows:
        return
    new_hash, seen = _hash(os.path.join(core.CV_DIR, fname)), {fname}
    ids = [r['id'] for r in rows]
    q = ','.join('?' * len(ids))
    seen |= {r['cv_path'] for r in conn.execute('SELECT cv_path FROM candidate_old_cvs WHERE candidate_id IN (%s)' % q, ids)}
    conn.execute('UPDATE candidates SET cv_path=?, cv_original_name=?, updated_at=? WHERE id IN (%s)' % q,
                 [fname, str(original or '')[:200], now] + ids)
    for r in rows:
        p = r['cv_path'] or ''
        if not p or p in seen:
            continue
        seen.add(p)
        full = os.path.join(core.CV_DIR, p)
        if new_hash and _hash(full) == new_hash:
            if not core._cv_file_shared(conn, p) and os.path.exists(full):
                os.remove(full)
            continue
        conn.execute('INSERT INTO candidate_old_cvs (company_id, candidate_id, cv_path, cv_original_name, replaced_at, replaced_by) '
                     'VALUES (?,?,?,?,?,?)', (co, r['id'], p, r['cv_original_name'] or '', now, int(real_user_id() or 0)))


def is_old_cv(conn, fname, co=None):
    r = conn.execute('SELECT candidate_id, company_id FROM candidate_old_cvs WHERE cv_path=? LIMIT 1', (fname,)).fetchone()
    return int(r['candidate_id']) if r and (co is None or int(r['company_id']) == int(co)) else 0


def on_delete(conn, co, cid):
    """A row is about to be deleted: older CVs go to the person's other rows, or
    are removed with the last one; the person's link survives without its root."""
    core = _core()
    conn.execute('DELETE FROM candidate_same_checks WHERE candidate_id=? OR other_id=?', (cid, cid))
    rest = [r for r in records(conn, co, cid) if r['id'] != cid]
    from modules import sa_links
    sa_links.on_delete(conn, cid, rest[0]['id'] if rest else 0)
    if rest:
        conn.execute('UPDATE candidate_old_cvs SET candidate_id=? WHERE candidate_id=?', (rest[0]['id'], cid))
        if any(int(r['copied_from'] or 0) == cid for r in rest):
            root = min(int(r['id']) for r in rest)
            for r in rest:
                conn.execute('UPDATE candidates SET copied_from=? WHERE id=?', (0 if r['id'] == root else root, r['id']))
        return
    files = [r['cv_path'] for r in conn.execute('SELECT cv_path FROM candidate_old_cvs WHERE candidate_id=?', (cid,))]
    conn.execute('DELETE FROM candidate_old_cvs WHERE candidate_id=?', (cid,))
    for p in files:
        full = os.path.join(core.CV_DIR, p)
        if not core._cv_file_shared(conn, p) and os.path.exists(full):
            os.remove(full)


# ══════════════════════════════════════════════════════════════════════════
#  Routes
# ══════════════════════════════════════════════════════════════════════════
def _can_see(conn, cid, write=False):
    from modules.access import can_see_candidate
    return can_see_candidate(conn, cid, write=write)


def _no_freelancer():
    from modules.freelancer import block_if_freelancer
    return block_if_freelancer()


@bp.route('/candidates/<int:cid>/old-cvs', methods=['GET'])
@login_required
def old_cvs(cid):
    blocked = _no_freelancer()
    if blocked:
        return blocked
    co, conn = effective_company_id(), get_db()
    try:
        ids = [r['id'] for r in records(conn, co, cid)]
        if not ids or not _can_see(conn, cid):
            return jsonify({'error': 'Not found'}), 404
        rows = conn.execute('SELECT id, cv_path, cv_original_name, replaced_at FROM candidate_old_cvs '
                            'WHERE company_id=? AND candidate_id IN (%s) ORDER BY id DESC' % ','.join('?' * len(ids)),
                            [co] + ids).fetchall()
        return jsonify({'ok': True, 'cvs': [dict(r) for r in rows]})
    finally:
        conn.close()


@bp.route('/candidates/<int:cid>/same-person', methods=['GET', 'POST'])
@login_required
def same_person(cid):
    blocked = _no_freelancer()
    if blocked:
        return blocked
    co, conn = effective_company_id(), get_db()
    try:
        ids = [r['id'] for r in records(conn, co, cid)]
        if not ids or not _can_see(conn, cid):
            return jsonify({'error': 'Not found'}), 404
        q = ','.join('?' * len(ids))
        checks = conn.execute("SELECT * FROM candidate_same_checks WHERE company_id=? AND status='open' "
                              'AND (candidate_id IN (%s) OR other_id IN (%s)) ORDER BY id' % (q, q), [co] + ids + ids).fetchall()
        if request.method == 'GET':
            out = []
            for k in checks:
                oid = k['other_id'] if k['candidate_id'] in ids else k['candidate_id']
                o = conn.execute('SELECT c.id, c.name, c.company, c.designation, c.mandate_id, m.role, m.status FROM candidates c '
                                 'LEFT JOIN mandates m ON m.id=c.mandate_id WHERE c.id=? AND c.owner_id=?', (oid, co)).fetchone()
                if not o or oid in ids or not _can_see(conn, oid):
                    continue
                out.append({'id': o['id'], 'name': o['name'] or '', 'company': o['company'] or '',
                            'designation': o['designation'] or '', 'mandate_id': o['mandate_id'], 'reason': k['reason'],
                            'job': 'Central Database' if o['status'] == 'central' else (o['role'] or '')})
            return jsonify({'ok': True, 'checks': out})
        d = request.get_json(silent=True) or {}
        try:
            oid = int(d.get('other_id') or 0)
        except (TypeError, ValueError):
            oid = 0
        k = next((x for x in checks if oid in (x['candidate_id'], x['other_id'])), None)
        if not k or oid in ids:
            return jsonify({'error': 'This question was already answered.'}), 404
        if not _can_see(conn, oid):
            return jsonify({'error': 'Not found'}), 404
        same = d.get('same') is True
        if same:
            new = conn.execute('SELECT * FROM candidates WHERE id=?', (k['candidate_id'],)).fetchone()
            old = conn.execute('SELECT * FROM candidates WHERE id=?', (k['other_id'],)).fetchone()
            _join(conn, co, old, new)
        conn.execute('UPDATE candidate_same_checks SET status=?, decided_by=?, decided_at=? WHERE id=?',
                     ('same' if same else 'different', int(real_user_id() or 0), ts(), k['id']))
        conn.commit()
        return jsonify({'ok': True, 'same': same})
    finally:
        conn.close()


def _join(conn, co, old, new):
    """The recruiter said "same person": one profile from both, newest facts first
    (by the LinkedIn rule when the newer record came from LinkedIn), one CV."""
    facts = {k: new[k] for k in TEXT + NUMS + LISTS + ('gender', 'naukri_ref') if k in new.keys()}
    facts['work_history'] = _wh_rows(conn, new['id'])
    cv = next((r for r in records(conn, co, new['id']) if r['cv_path']), None) \
        or next((r for r in records(conn, co, old['id']) if r['cv_path']), None)
    li = (new['source_channel'] or '') == 'linkedin'
    # the known profile takes the new facts first, then every row gets the result
    update_person(conn, co, old['id'], facts, 'LinkedIn' if li else 'the newer profile', 'linkedin' if li else 'latest')
    merged = conn.execute('SELECT * FROM candidates WHERE id=?', (old['id'],)).fetchone()
    history = _wh_rows(conn, old['id'])
    link(conn, co, [old, new])
    facts = {k: merged[k] for k in facts if k in merged.keys()}
    facts['work_history'] = history
    update_person(conn, co, old['id'], facts)
    if cv:
        store_cv(conn, co, old['id'], cv['cv_path'], cv['cv_original_name'])
    conn.execute('INSERT INTO candidate_events (candidate_id, event_type, detail, created_at) VALUES (?,?,?,?)',
                 (old['id'], 'note', 'Two profiles of this person joined into one', ts()))
