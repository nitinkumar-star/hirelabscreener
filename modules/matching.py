"""
RecruitOS — Vector matching tabs (Oct 2026)

  GET  /api/match/candidate/<cid>/jobs         Candidate profile -> "Job Matching" tab
  GET  /api/match/mandate/<mid>/candidates     Mandate -> "Matching Candidates" tab
  POST /api/match/mandate/<mid>/add            Add selected people to this job's pipeline
  POST /api/match/mandate/<mid>/feedback       "Not a fit" (hide + teach the AI check) / undo
  POST /api/match/mandate/<mid>/ai-check       AI re-check of up to 30 people (Naukri Screener rubric)

Candidate -> jobs ("Job Matching") still ranks by embeddings only.

Mandate -> candidates (v3, Dec 2026): EVERY person the user may see is scored by
modules/match_rank.py: function first, then core skills, title, company,
experience, CTC, location and, when there is one, the AI vector. Nobody needs a
vector to be listed, and the tab works when the AI account is off. Rejections by
the same client, old "not suitable / not interested" stages, the recruiter's own
"Not a fit" marks and the AI verdict are applied on top.

A candidate row belongs to ONE mandate. Adding someone who already sits in
another job makes a COPY in this job (owner's decision, Oct 2026; since
phase D every screen goes through place_in_job below): profile,
resume file, work history and vectors are copied; pipeline state (stage,
offers, follow-up timers, WhatsApp state, feedback) is not. Central-database
people are MOVED (the existing pool behaviour). Copies are linked through
candidates.copied_from so a person shows ONCE in every list.

Additive only: new column candidates.copied_from; new routes. Nothing else changes.
"""

import re
import json
import hashlib
from flask import Blueprint, request, jsonify

from modules.shared import get_db, ts, effective_company_id, real_user_id, login_required, _core
from modules import ra_suggest, register_migration

bp = Blueprint('matching', __name__, url_prefix='/api/match')

# Profile columns copied into a new pipeline. Everything not listed (stage,
# offers, billing, follow-up/WhatsApp timers, feedback, update tokens …) starts
# fresh in the new job.
PROFILE_COLS = (
    'name', 'company', 'designation', 'experience', 'ctc_current', 'ctc_expected', 'notice_period',
    'location', 'preferred_location', 'phone', 'email', 'qualification', 'specialization',
    'key_skills', 'secondary_skills', 'career_summary', 'industry_background', 'is_mnc',
    'key_skill_tags', 'domain_tags', 'product_handles', 'function_tags',
    'cv_path', 'cv_original_name', 'linkedin_url', 'ai_insight_cv', 'source_channel', 'referrer_name',
    'gender', 'naukri_ref', 'geography_tags', 'yearly_target', 'team_direct', 'team_indirect',
    'do_not_email', 'unsub_at', 'sourced_by', 'sourced_at', 'experience_intelligence', 'xp_derived_at',
    # the vector is about the PERSON, so it stays valid in the new job
    'embedding', 'embedding_text', 'embedded_at', 'embedding_model', 'embedding_version',
    'embedding_dimension', 'embedding_status', 'embedding_text_version', 'embedding_vec',
)
DEAD_STAGES = {'not interested', 'not suitable', 'screened-out', 'client rejected on paper',
               'client rejected after interview', 'interview backout'}
MAX_ADD = 200
CLIENT_REJECT_STAGES = ('client rejected on paper', 'client rejected after interview')
AI_CHECK_MAX = 30          # people per AI check


@register_migration
def _migrate_matching(conn):
    try:
        conn.execute('ALTER TABLE candidates ADD COLUMN copied_from INTEGER DEFAULT 0')
    except Exception:
        pass
    try:
        conn.execute('CREATE INDEX IF NOT EXISTS idx_candidates_copied_from ON candidates(copied_from)')
    except Exception:
        pass
    # the recruiter's "Not a fit" marks in the Matching Candidates tab (per job, per person)
    conn.execute('''CREATE TABLE IF NOT EXISTS match_feedback (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL DEFAULT 0,
        mandate_id INTEGER NOT NULL,
        person_key INTEGER NOT NULL,
        candidate_id INTEGER NOT NULL DEFAULT 0,
        verdict TEXT NOT NULL DEFAULT 'no',
        reason TEXT DEFAULT '',
        profile_line TEXT DEFAULT '',
        created_by INTEGER DEFAULT 0,
        created_at TEXT DEFAULT '',
        UNIQUE(company_id, mandate_id, person_key))''')
    # AI checks, kept so re-opening the tab costs nothing; void when the job,
    # its breakdown / rules, or the person's profile change (hashes)
    conn.execute('''CREATE TABLE IF NOT EXISTS match_ai_checks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL DEFAULT 0,
        mandate_id INTEGER NOT NULL,
        candidate_id INTEGER NOT NULL,
        job_hash TEXT DEFAULT '',
        card_hash TEXT DEFAULT '',
        verdict TEXT DEFAULT '',
        score INTEGER,
        reason TEXT DEFAULT '',
        flags TEXT DEFAULT '[]',
        created_by INTEGER DEFAULT 0,
        created_at TEXT DEFAULT '',
        UNIQUE(company_id, mandate_id, candidate_id))''')
    conn.commit()


# ── helpers ──────────────────────────────────────────────────────────────
def _cid():
    return int(effective_company_id() or 0)


def _err(msg, code=400, **extra):
    return jsonify(dict({'ok': False, 'error': msg}, **extra)), code


def _digits(p):
    d = re.sub(r'\D', '', str(p or ''))
    return d[-10:] if len(d) >= 10 else ''


def _person_key(row):
    """Same person across copies: the root of the copy chain."""
    return int(row['copied_from'] or 0) or int(row['id'])


def _vec(blob):
    core = _core()
    if not blob:
        return None
    try:
        if getattr(core, '_HAS_NUMPY', False):
            return core._np.frombuffer(blob, dtype=core._np.float32)
        import array
        a = array.array('f')
        a.frombytes(blob)
        return a
    except Exception:
        return None


def _pct(sim):
    return round(max(0.0, float(sim)) * 100, 1)


def _where_kind(row, central_mid):
    """Where a person currently sits: pool | active | dead | closed."""
    if int(row['mandate_id'] or 0) == central_mid or (row['m_status'] or '') == 'central':
        return 'pool'
    if (row['m_status'] or '') != 'active':
        return 'closed'
    if (row['stage'] or '').strip().lower() in DEAD_STAGES:
        return 'dead'
    return 'active'


def _people_in_mandate(conn, mid, company_id):
    """Person keys already in this mandate (originals and copies)."""
    keys, phones = set(), set()
    for r in conn.execute('SELECT id, copied_from, phone FROM candidates WHERE mandate_id=? AND owner_id=?',
                          (mid, company_id)):
        keys.add(_person_key(r))
        keys.add(int(r['id']))
        if _digits(r['phone']):
            phones.add(_digits(r['phone']))
    return keys, phones


# ══════════════════════════════════════════════════════════════════════════
#  Candidate -> matching jobs
# ══════════════════════════════════════════════════════════════════════════
@bp.route('/candidate/<int:cid>/jobs', methods=['GET'])
@login_required
def candidate_jobs(cid):
    from modules.access import mandate_scope_sql
    core = _core()
    co = _cid()
    conn = get_db()
    try:
        c = conn.execute('SELECT id, name, phone, copied_from, embedding_vec, embedding_status, embedding_text_version, '
                         'cv_path FROM candidates WHERE id=? AND owner_id=?', (cid, co)).fetchone()
        if not c:
            return _err('Not found', 404)
        cvec = _vec(c['embedding_vec'])
        if cvec is None:
            try:
                core.queue_embedding_job(cid, conn)
            except Exception:
                pass
            return jsonify({'ok': True, 'pending': True, 'results': [],
                            'message': 'This candidate\'s AI profile is being built. Open this tab again in a minute.'})
        # every job this PERSON already sits in (this record + its copies)
        root = _person_key(c)
        mine = {int(r['mandate_id'] or 0) for r in conn.execute(
            'SELECT mandate_id FROM candidates WHERE owner_id=? AND (id=? OR copied_from=? OR id=?)',
            (co, root, root, cid))}
        ms, mp = mandate_scope_sql('m.id')
        rows = conn.execute(
            "SELECT m.*, mv.embedding_vec AS jd_vec FROM mandates m "
            "JOIN mandate_vectors mv ON mv.mandate_id=m.id "
            "WHERE m.owner_id=? AND m.status='active' AND mv.status='completed' AND mv.embedding_vec IS NOT NULL" + ms,
            [co] + mp).fetchall()
        from modules.embed_google import scale
        gain, shift = scale(co)
        out, no_jd = [], 0
        for r in rows:
            if not _has_jd_content(core, r):
                no_jd += 1
                continue
            jv = _vec(r['jd_vec'])
            if jv is None or len(jv) != len(cvec):
                continue
            sim = core.cosine(list(cvec), list(jv)) * gain + shift
            out.append({'mandate_id': r['id'], 'role': r['role'] or '', 'client': r['client'] or '',
                        'location': r['location'] or '', 'score': _pct(sim), 'in_this_job': r['id'] in mine})
        out.sort(key=lambda x: -x['score'])
        no_vec = conn.execute(
            "SELECT COUNT(*) FROM mandates m LEFT JOIN mandate_vectors mv ON mv.mandate_id=m.id AND mv.status='completed' "
            "WHERE m.owner_id=? AND m.status='active' AND mv.mandate_id IS NULL" + ms, [co] + mp).fetchone()[0]
        has_resume = bool(c['cv_path']) and (c['embedding_text_version'] or '').endswith('v2')
        return jsonify({'ok': True, 'candidate_id': cid, 'results': out,
                        'jobs_without_vector': no_vec + no_jd, 'resume_in_vector': has_resume})
    finally:
        conn.close()


# ══════════════════════════════════════════════════════════════════════════
#  Mandate -> matching candidates
# ══════════════════════════════════════════════════════════════════════════
def _has_jd_content(core, m):
    """A role title alone is not a reliable basis for matching: require the JD
    body, skills or a boolean query (what mandate_jd_text embeds besides names)."""
    keys = m.keys()
    if str(m['jd'] if 'jd' in keys else '').strip():
        return True
    if 'boolean_query' in keys and str(m['boolean_query'] or '').strip():
        return True
    try:
        return bool(core.mandate_skills(m, 'must_have_skills') or core.mandate_skills(m, 'good_to_have_skills'))
    except Exception:
        return False


def _jd_vector(conn, mid):
    """Stored JD vector; if missing, build it now (one embedding call)."""
    core = _core()
    m = conn.execute('SELECT * FROM mandates WHERE id=?', (mid,)).fetchone()
    if not m:
        return None, 'Not found'
    if not _has_jd_content(core, m):
        return None, 'This job has no JD yet. Add the JD (or must-have skills) in Mandate Setup to get matches.'
    v = core._mandate_jd_vector(conn, mid)
    if v is not None:
        try:
            r = conn.execute("SELECT embedding_text_version FROM mandate_vectors WHERE mandate_id=?", (mid,)).fetchone()
            stale = bool(r) and bool(r['embedding_text_version']) and r['embedding_text_version'] != core.JD_TEXT_TEMPLATE
        except Exception:
            stale = False
        if stale and core.get_setting('embedding_api_key', ''):
            try:                                   # one call; on failure the old vector is still used
                core.embed_mandate_jd(conn, m, core.get_setting('embedding_api_key', ''))
                conn.commit()
                v = core._mandate_jd_vector(conn, mid) or v
            except Exception as e:
                print(f'[matching] JD re-embed failed for {mid}: {e}')
        return v, None
    key = core.get_setting('embedding_api_key', '')
    if not key:
        return None, 'Embedding API key is not set (Settings).'
    try:
        core.embed_mandate_jd(conn, m, key)
        conn.commit()
    except Exception as e:
        print(f'[matching] JD embed failed for {mid}: {e}')
    v = core._mandate_jd_vector(conn, mid)
    return (v, None) if v is not None else (None, 'Could not build the JD vector right now. Try again in a minute.')


def _ai_vector(conn, core, m):
    """(JD vector or None, note for the recruiter or '', pending message or '').
    A missing vector never stops the tab; the last good one is used when the JD
    could not be embedded again."""
    if not _has_jd_content(core, m):
        return None, '', 'This job has no JD yet. Add the JD (or must-have skills) in Mandate Setup to get matches.'
    v, _msg = _jd_vector(conn, m['id'])
    if v is not None:
        return list(v), '', ''
    from modules import embed_guard
    key = core.get_setting('embedding_api_key', '')
    err = getattr(core, '_LAST_EMBED_ERROR', '') if key else 'no embedding API key set'
    try:
        r = conn.execute('SELECT embedding_vec FROM mandate_vectors WHERE mandate_id=? AND embedding_vec IS NOT NULL',
                         (m['id'],)).fetchone()
        old = _vec(r['embedding_vec']) if r else None
    except Exception:
        old = None
    note = embed_guard.off_message(err, core.get_setting('embedding_base_url', ''))
    if old is not None and len(old):
        return [float(x) for x in old], note + ' The AI part of the score uses the earlier version of this JD.', ''
    return None, note, ''


def _best_record(rows):
    """The record that speaks for a person with several: the most complete, then the newest."""
    filled = lambda r: sum(1 for k in ('designation', 'company', 'experience', 'ctc_current', 'location', 'key_skills')
                           if str(r[k] or '').strip() not in ('', '0', '0.0', '[]'))
    return max(rows, key=lambda r: (filled(r), str(r['updated_at'] or ''), r['id']))


def _stage_dates(conn, rows):
    """{candidate id: when it got its present stage}"""
    out = {}
    ids = {int(r['id']): (r['stage'] or '').strip().lower() for r in rows}
    lst = list(ids)
    for i in range(0, len(lst), 500):
        ch = lst[i:i + 500]
        for h in conn.execute(f"SELECT candidate_id, to_stage, created_at FROM stage_history WHERE candidate_id IN "
                              f"({','.join('?' * len(ch))}) ORDER BY id", ch):
            if (h['to_stage'] or '').strip().lower() == ids[h['candidate_id']]:
                out[h['candidate_id']] = h['created_at'] or ''
    return out


def _month(iso):
    try:
        import datetime
        return datetime.date.fromisoformat(str(iso)[:10]).strftime('%b %Y')
    except ValueError:
        return ''


def _job_context(conn, core, m):
    """(spec, breakdown, rules) for one job. Never calls the AI: an existing
    job breakdown is used when there is one, else the mandate's own fields."""
    from modules import match_rank as mr
    prof = {}
    try:
        from modules.job_profile import ensure
        got = ensure(conn, core, m, create=False)
        prof = (got or {}).get('profile') or {}
    except Exception as e:
        print(f'[matching] breakdown unavailable for {m["id"]}: {e}')
    groups, excluded = [], []
    try:
        bq = str(m['boolean_query'] or '').strip() if 'boolean_query' in m.keys() else ''
        if bq:
            groups, excluded = core.boolean_groups(core.parse_boolean_query(bq))
    except Exception:
        pass
    try:
        must = core.mandate_skills(m, 'must_have_skills')
    except Exception:
        must = []
    rules = []
    try:
        from modules.naukri_screen import _get_state
        rules = _get_state(conn, m['id'])[0]
    except Exception:
        pass
    from modules import ma_limits
    spec = mr.job_spec(m, prof, groups, excluded, must)
    spec['client_limits'] = ma_limits.active(conn, m['owner_id'], m['client'])
    return spec, prof, rules


def _client_rejected(conn, co, client):
    """Person keys and phones this client has already rejected (any job of theirs)."""
    keys, phones = set(), set()
    c = (client or '').strip().lower()
    if not c:
        return keys, phones
    q = ','.join('?' * len(CLIENT_REJECT_STAGES))
    for r in conn.execute(
            f"SELECT c.id, c.copied_from, c.phone FROM candidates c JOIN mandates m ON m.id=c.mandate_id "
            f"WHERE c.owner_id=? AND LOWER(TRIM(COALESCE(m.client,'')))=? AND LOWER(TRIM(COALESCE(c.stage,''))) IN ({q})",
            [co, c] + list(CLIENT_REJECT_STAGES)):
        keys.add(_person_key(r))
        if _digits(r['phone']):
            phones.add(_digits(r['phone']))
    return keys, phones


def _not_a_fit(conn, co, mid):
    try:
        return {int(r['person_key']): r['reason'] or '' for r in conn.execute(
            "SELECT person_key, reason FROM match_feedback WHERE company_id=? AND mandate_id=? AND verdict='no'", (co, mid))}
    except Exception:
        return {}


def _ai_cache(conn, co, mid):
    try:
        return {int(r['candidate_id']): r for r in conn.execute(
            'SELECT * FROM match_ai_checks WHERE company_id=? AND mandate_id=?', (co, mid))}
    except Exception:
        return {}


def _h(text):
    return hashlib.sha1(str(text or '').encode('utf-8')).hexdigest()[:16]


def _history(conn, cid, n=4):
    out = []
    for w in conn.execute('SELECT company, designation FROM work_history WHERE candidate_id=? AND COALESCE(is_current,0)=0 '
                          'ORDER BY sort_order, id LIMIT ?', (cid, n)):
        co, dg = (w['company'] or '').strip(), (w['designation'] or '').strip()
        if co or dg:
            out.append(dg + (' at ' + co if co and dg else co))
    return out


def _card(conn, r):
    from modules import match_rank as mr
    from modules.naukri_screen import redact
    keys = r.keys()
    txt = mr.card_text(r, _history(conn, r['id']), mr.resume_part(r['embedding_text'] if 'embedding_text' in keys else ''))
    return redact(txt)[:1800]


SCORE_COLS = ('c.id, c.name, c.designation, c.company, c.experience, c.location, c.preferred_location, c.phone, c.email, '
              'c.stage, c.mandate_id, c.copied_from, c.cv_path, c.embedding_text_version, c.embedding_text, c.ctc_current, '
              'c.ctc_expected, c.notice_period, c.key_skills, c.secondary_skills, c.key_skill_tags, c.domain_tags, '
              'c.product_handles, c.function_tags, c.role_family, c.updated_at, c.industry_background, c.career_summary, c.qualification, '
              'm.role AS m_role, m.client AS m_client, m.status AS m_status')


def _score_cols(conn):
    have = {r[1] for r in conn.execute('PRAGMA table_info(candidates)')}
    out = []
    for part in SCORE_COLS.split(', '):
        col = part.strip()
        if col.startswith('c.') and col[2:] not in have:
            out.append("'' AS " + col[2:])
        else:
            out.append(col)
    return ', '.join(out)


@bp.route('/mandate/<int:mid>/candidates', methods=['GET'])
@login_required
def mandate_candidates(mid):
    """Everybody the user may see, ranked by modules/match_rank.py.
    ?limit= (50) ?min= final score floor ?show_out=1 also list out-of-range people
    ?show_hidden=1 also list people marked "Not a fit"
    ?include_over=1 people who fit but are more than 20% over budget join the list."""
    from modules import match_rank as mr
    core = _core()
    co = _cid()
    try:
        limit = max(1, min(int(request.args.get('limit') or 50), 200))
        min_pct = float(request.args.get('min') or 0)
    except ValueError:
        return _err('limit/min must be numbers')
    show_out = request.args.get('show_out') in ('1', 'true')
    show_hidden = request.args.get('show_hidden') in ('1', 'true')
    include_over = request.args.get('include_over') in ('1', 'true')
    conn = get_db()
    try:
        m = conn.execute('SELECT * FROM mandates WHERE id=? AND owner_id=?', (mid, co)).fetchone()
        if not m:
            return _err('Not found', 404)
        jd, ai_note, pending = _ai_vector(conn, core, m)
        if pending:
            return jsonify({'ok': True, 'pending': True, 'results': [], 'message': pending})
        # AI similarity of everybody who has a vector (recruiter scope is inside _search_rank)
        max_c = int(core._search_cfg('search_max_candidates'))
        ranked, scanned = core._search_rank(conn, jd, -1.0, max_c, max_c, co) if jd is not None else ([], 0)
        if jd is not None and scanned and not ranked:
            ai_note = ('AI search is off: the profiles were read by another AI model than this JD. People are matched on '
                       'function, company, skills, title, experience, CTC and city.')
        sim_of = {cid: s for s, cid in ranked}
        mean, std = mr.calibrate(sim_of.values())
        spec, _prof, _rules = _job_context(conn, core, m)
        in_keys, in_phones = _people_in_mandate(conn, mid, co)
        rej_keys, rej_phones = _client_rejected(conn, co, m['client'])
        nofit = _not_a_fit(conn, co, mid)
        ra_marks, ra_no = ra_suggest.marks(conn, co, mid), ra_suggest.marks(conn, co, mid, 'not_fit')
        # "RA suggested": shown first, the score stays
        cache = _ai_cache(conn, co, mid)
        job_hash = _ai_job_hash(conn, core, m)
        central_mid = 0
        try:
            central_mid = int(core.get_or_create_central_mandate() or 0)
        except Exception:
            pass
        # the same scope _search_rank uses: this company, and for a recruiter the
        # pool plus the jobs assigned to them
        scope, sp = core._cs('c.mandate_id')
        rows = conn.execute(f"SELECT {_score_cols(conn)} FROM candidates c LEFT JOIN mandates m ON m.id=c.mandate_id "
                            f"WHERE c.owner_id=?{scope} ORDER BY c.id LIMIT ?", [co] + sp + [max_c]).fetchall()
        groups, by_key = [], {}
        for r in rows:                                     # one group per person: copies, or the same phone
            key, ph = _person_key(r), _digits(r['phone'])
            g = by_key.get(('p', key)) or (by_key.get(('ph', ph)) if ph else None)
            if g is None:
                g = []
                groups.append(g)
            g.append(r)
            by_key[('p', key)] = g
            if ph:
                by_key.setdefault(('ph', ph), g)
        old_no = [r for r in rows if (r['stage'] or '').strip().lower() in DEAD_STAGES]
        said_no = _stage_dates(conn, old_no)
        order = []
        for g in groups:
            keys = {_person_key(r) for r in g} | {int(r['id']) for r in g}
            phones = {_digits(r['phone']) for r in g} - {''}
            if keys & in_keys or phones & in_phones:
                continue                                   # already in this job
            r = _best_record(g)
            cid, key = r['id'], _person_key(r)
            sims = [sim_of[x['id']] for x in g if x['id'] in sim_of]
            sim = sim_of.get(cid, max(sims) if sims else None)
            kind = _where_kind(r, central_mid)
            sc = mr.score(r, spec, sim, mean, std, r['embedding_text'] or '')
            no = [x for x in g if (x['stage'] or '').strip().lower() in DEAD_STAGES]
            if no:                                         # on any job, open or closed: lower, and say when
                last = max(no, key=lambda x: said_no.get(x['id'], ''))
                when = _month(said_no.get(last['id'], ''))
                mr.penalise(sc, 5, 'was ' + last['stage'].strip().lower() + (' (%s)' % when if when else ''))
            if keys & rej_keys or phones & rej_phones:
                mr.mark_out(sc, 'Rejected by %s before' % (m['client'] or 'this client'))
            ai = cache.get(cid)
            if ai is not None and ai['job_hash'] == job_hash and ai['card_hash'] == _h(_card(conn, r)):
                try:
                    flags = json.loads(ai['flags'] or '[]')
                except Exception:
                    flags = []
                mr.apply_ai(sc, {'verdict': ai['verdict'], 'score': ai['score'], 'reason': ai['reason'] or '',
                                 'flags': flags, 'at': ai['created_at'] or ''})
            item = {
                'id': r['id'], 'name': r['name'] or '', 'designation': r['designation'] or '',
                'company': r['company'] or '', 'experience': r['experience'], 'location': r['location'] or '',
                'phone': r['phone'] or '', 'ctc_current': r['ctc_current'], 'notice_period': r['notice_period'],
                'vector_score': _pct(sim) if sim is not None else None, 'where': kind,
                'current_job': '' if kind == 'pool' else ((r['m_role'] or '') + (' — ' + r['m_client'] if r['m_client'] else '')),
                'current_mandate_id': r['mandate_id'], 'current_stage': r['stage'] or '',
                'resume_in_vector': bool(r['cv_path']) and (r['embedding_text_version'] or '').endswith('v2'),
                'action': 'move' if kind == 'pool' else 'copy', 'also_in': len(g) - 1,
                'not_a_fit': bool(keys & set(nofit)),
                'ra': next((w[k] for w in (ra_marks, ra_no) for k in keys if k in w), None),
                'not_a_fit_reason': next((nofit[k] for k in keys if k in nofit), ''),
            }
            item.update(sc)
            order.append(item)
        n_over = sum(1 for x in order if x['over_budget_fit'] and not x['not_a_fit'])
        if include_over:
            for x in order:
                mr.include_over_budget(x)
        # in range first; the job's own function before nearby / unclear ones; an AI "skip" last
        order.sort(key=lambda x: (not x['ra'] or x['not_a_fit'], x['out_of_range'], 2 if (x.get('ai') or {}).get('verdict') == 'skip' else x['tier'],
                                  -x['score'], -(x['vector_score'] or 0), x['id']))
        n_out = sum(1 for x in order if x['out_of_range'] and not x['not_a_fit'])
        hidden_nofit = sum(1 for x in order if x['not_a_fit'])
        shown = [x for x in order
                 if (show_hidden or not x['not_a_fit'])
                 and (x['ra'] or ((show_out or not x['out_of_range'] or x['not_a_fit'])
                                  and x['score'] >= min_pct))]
        not_embedded = conn.execute(
            "SELECT COUNT(*) FROM candidates WHERE owner_id=? AND (embedding IS NULL OR embedding IN ('', '[]'))",
            (co,)).fetchone()[0]
        return jsonify({'ok': True, 'mandate_id': mid, 'job': (m['role'] or '') + (' — ' + m['client'] if m['client'] else ''),
                        'results': shown[:limit], 'scanned': len(rows), 'with_ai': len(sim_of),
                        'ai_search': {'on': bool(sim_of), 'message': ai_note},
                        'job_function': mr.mt.FUNCTIONS.get(spec['function'], ''),
                        'over_budget': n_over, 'include_over': include_over, 'not_embedded': not_embedded,
                        'more': len(shown) > limit, 'out_of_range': n_out, 'not_a_fit': hidden_nofit,
                        'ai_checked': sum(1 for x in shown[:limit] if x.get('ai')),
                        'job_limits': {'exp_min': spec['exp_min'], 'exp_max': spec['exp_max'], 'ctc_max': spec['ctc_max'],
                                       'locations': spec['locations'], 'core_items': [i['label'] for i in spec['items']],
                                       'excluded': spec['excluded'], 'has_breakdown': bool(_prof)},
                        'weights': mr.WEIGHTS})
    finally:
        conn.close()


# ══════════════════════════════════════════════════════════════════════════
#  "Not a fit" — the recruiter's own mark, per job
# ══════════════════════════════════════════════════════════════════════════
def _set_fit(conn, co, mid, cid, verdict, reason):
    """Save or clear "Not a fit". False when the user may not see the person."""
    from modules.access import can_see_candidate
    src = conn.execute('SELECT id, copied_from, designation, company, experience FROM candidates WHERE id=? AND owner_id=?',
                       (cid, co)).fetchone()
    if not src or not can_see_candidate(conn, cid):
        return False
    key = _person_key(src)
    if verdict == 'clear':
        conn.execute('DELETE FROM match_feedback WHERE company_id=? AND mandate_id=? AND person_key=?', (co, mid, key))
        ra_suggest.decide(conn, co, mid, src, 'open')
    else:
        line = ' / '.join(x for x in [
            ((src['designation'] or '') + (' at ' + src['company'] if src['company'] else '')).strip(),
            ('%g yrs' % float(src['experience'])) if (src['experience'] or 0) else ''] if x)
        conn.execute('''INSERT INTO match_feedback (company_id, mandate_id, person_key, candidate_id, verdict, reason,
                            profile_line, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(company_id, mandate_id, person_key) DO UPDATE SET verdict=excluded.verdict,
                            reason=excluded.reason, candidate_id=excluded.candidate_id, profile_line=excluded.profile_line,
                            created_by=excluded.created_by, created_at=excluded.created_at''',
                     (co, mid, key, cid, 'no', reason, line[:200], int(real_user_id() or 0), ts()))
        ra_suggest.decide(conn, co, mid, src, 'not_fit', reason)
    conn.commit()
    return True


@bp.route('/mandate/<int:mid>/feedback', methods=['POST'])
@login_required
def mandate_feedback(mid):
    """{candidate_id, verdict: 'no' | 'clear', reason?}. 'no' hides the person
    from this job's matches and is shown to the AI check as a past decision."""
    from modules.access import can_see_mandate
    co = _cid()
    d = request.get_json(silent=True) or {}
    try:
        cid = int(d.get('candidate_id'))
    except (TypeError, ValueError):
        return _err('candidate_id required')
    verdict = str(d.get('verdict') or 'no').strip().lower()
    if verdict not in ('no', 'clear'):
        return _err('verdict must be no or clear')
    reason = re.sub(r'\s+', ' ', str(d.get('reason') or '')).strip()[:300]
    conn = get_db()
    try:
        m = conn.execute('SELECT id FROM mandates WHERE id=? AND owner_id=?', (mid, co)).fetchone()
        if not m or not can_see_mandate(conn, mid, write=True):
            return _err('Not found', 404)
        if not _set_fit(conn, co, mid, cid, verdict, reason):
            return _err('Not found', 404)
        return jsonify({'ok': True, 'candidate_id': cid, 'verdict': verdict})
    finally:
        conn.close()


# ══════════════════════════════════════════════════════════════════════════
#  AI check — the Naukri Screener's rubric, run on ATS profiles
# ══════════════════════════════════════════════════════════════════════════
def _ai_limits(m, prof, spec):
    limits = dict((prof or {}).get('limits') or {})
    for k in ('exp_min', 'exp_max', 'ctc_max'):
        if spec.get(k):
            limits[k] = spec[k]
    if spec.get('locations'):
        limits['locations'] = spec['locations']
    return limits


def _ai_system(conn, core, m, with_past=True):
    """(system prompt, limits, prof, rules, spec) — the same prompt the Naukri Screener uses."""
    from modules import naukri_screen as ns
    spec, prof, rules = _job_context(conn, core, m)
    try:
        from modules.job_profile import profile_text
        breakdown = profile_text(prof) or '(not available)'
    except Exception:
        breakdown = '(not available)'
    past = ''
    if with_past:
        past = ns.past_decisions(conn, m['id'])
        try:
            fb = conn.execute("SELECT profile_line, reason FROM match_feedback WHERE company_id=? AND mandate_id=? "
                              "AND verdict='no' ORDER BY id DESC LIMIT 10", (_cid(), m['id'])).fetchall()
        except Exception:
            fb = []
        if fb:
            past += ('\nPROFILES THE RECRUITER MARKED "NOT A FIT" FOR THIS JOB IN THE ATS (learn the pattern):\n'
                     + '\n'.join('- %s%s' % (r['profile_line'] or 'profile', (' — because: ' + r['reason']) if r['reason'] else '')
                                 for r in fb) + '\n')
    from modules.ra_rules import for_ai
    ai_rules = for_ai(conn, m['id'], rules)
    rules = ai_rules['rules']
    system = ns.SCREEN_PROMPT_V2.format(budget=ns.budget_line(m), rules=ai_rules['text'], job=ns.job_brief(core, m),
                                        breakdown=breakdown, past=past)
    return system, _ai_limits(m, prof, spec), prof, rules, spec


def _ai_job_hash(conn, core, m):
    """Changes when the job, its breakdown or its rules change (not with every new past decision)."""
    try:
        system, _l, _p, _r, spec = _ai_system(conn, core, m, with_past=False)
        lim = spec['client_limits']
        return _h('v3|' + system + (json.dumps(lim, sort_keys=True) if lim else ''))    # v3: 20% over budget is no reject
    except Exception:
        return ''


@bp.route('/mandate/<int:mid>/ai-check', methods=['POST'])
@login_required
def mandate_ai_check(mid):
    """{candidate_ids: [...]} (max 30). Each person's ATS profile is turned into a
    short card and judged with the Naukri Screener's rubric (role / domain / core
    fit from the AI, numbers and the final score in code). Results are kept per
    job and person, and blended into the Matching Candidates score."""
    from modules.access import can_see_mandate, can_see_candidate
    from modules import naukri_screen as ns
    from modules import card_facts as cf
    from modules import match_rank as mr
    core = _core()
    co = _cid()
    d = request.get_json(silent=True) or {}
    ids = d.get('candidate_ids') or []
    if not isinstance(ids, list) or not ids:
        return _err('candidate_ids required')
    conn = get_db()
    try:
        m = conn.execute('SELECT * FROM mandates WHERE id=? AND owner_id=?', (mid, co)).fetchone()
        if not m or not can_see_mandate(conn, mid):
            return _err('Not found', 404)
        key = ns._deepseek_key(core)
        if not key:
            return _err('DeepSeek is not set up. Add the DeepSeek API key in Settings.', 400)
        uid = int(real_user_id() or 0)
        if not ns._rate_ok('screen', uid, ns.SCREEN_LIMIT):
            return _err('Too many AI checks in the last 10 minutes. Wait a little and retry.', 429)
        system, limits, prof, rules, spec = _ai_system(conn, core, m)
        job_hash = _ai_job_hash(conn, core, m)
        cols = _score_cols(conn)
        cards, rows = [], {}
        for raw in ids[:AI_CHECK_MAX]:
            try:
                cid = int(raw)
            except (TypeError, ValueError):
                continue
            if cid in rows:
                continue
            r = conn.execute(f'SELECT {cols} FROM candidates c LEFT JOIN mandates m ON m.id=c.mandate_id '
                             f'WHERE c.id=? AND c.owner_id=?', (cid, co)).fetchone()
            if not r or not can_see_candidate(conn, cid):
                continue
            txt = _card(conn, r)
            if len(txt) < 20:
                continue
            rows[cid] = r
            cards.append({'key': str(cid), 'text': txt})
        if not cards:
            return _err('None of these candidates has enough profile data for an AI check.', 400)

        companies = mr.mt.resolve_companies(prof.get('companies'), m['client'])
        facts = {}
        for c in cards:
            r = rows[int(c['key'])]
            f = cf.card_facts(c['text'], limits, companies)
            # the ATS has these as fields: trust them over the text
            if (r['experience'] or 0) > 0:
                f['exp'] = float(r['experience'])
            if (r['ctc_current'] or 0) > 0:
                f['ctc'] = float(r['ctc_current'])
            try:
                if int(float(r['notice_period'] or 0)) > 0:
                    f['notice'] = int(float(r['notice_period']))
            except (TypeError, ValueError):
                pass
            lp, _n = mr._loc_part(r['location'], r['preferred_location'], spec)
            f['location_ok'] = None if lp is None else (lp >= 100)
            if spec['client_limits']:
                from modules import ma_limits
                f.update(ma_limits.on_profile(spec['client_limits'], r['company'], c['text']))
            facts[c['key']] = f
        relaxed_ok = cf.rules_mention_budget(rules)
        chunks = [cards[x:x + ns.SCREEN_CHUNK] for x in range(0, len(cards), ns.SCREEN_CHUNK)]
        got = ns._screen_chunks(core, key, system, chunks, facts)
        out, failed, last_exc = {}, 0, None
        for chunk, (raw, exc) in zip(chunks, got):
            ck = [c['key'] for c in chunk]
            if exc is not None:
                if type(exc).__name__ == 'TokenCapError':
                    return ns._ai_error(core, exc)
                failed += 1
                last_exc = exc
                continue
            rub = ns.rubric_items(raw, ck)
            res = []
            if rub:
                for k in ck:
                    if k in rub:
                        x = cf.combine(rub[k], facts[k], limits, over_ok=mr.OVER_OK,
                                       budget_relaxed=relaxed_ok and bool(rub[k].get('budget_ok_by_rule')))
                        x['key'] = k
                        res.append(x)
            else:
                res = [x for x in ns.normalize_results(raw, ck) if x['verdict'] != 'unknown']
            for x in res:
                out[int(x['key'])] = x
        if failed == len(chunks):
            return ns._ai_error(core, last_exc)
        now = ts()
        for cid, x in out.items():
            conn.execute('''INSERT INTO match_ai_checks (company_id, mandate_id, candidate_id, job_hash, card_hash, verdict,
                                score, reason, flags, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                            ON CONFLICT(company_id, mandate_id, candidate_id) DO UPDATE SET job_hash=excluded.job_hash,
                                card_hash=excluded.card_hash, verdict=excluded.verdict, score=excluded.score,
                                reason=excluded.reason, flags=excluded.flags, created_by=excluded.created_by,
                                created_at=excluded.created_at''',
                         (co, mid, cid, job_hash, _h(next(c['text'] for c in cards if c['key'] == str(cid))),
                          x['verdict'], x['score'], x.get('reason') or '', json.dumps(x.get('flags') or []), uid, now))
        conn.commit()
        cnt = {v: sum(1 for x in out.values() if x['verdict'] == v) for v in ('open', 'maybe', 'skip')}
        try:
            conn.execute('INSERT INTO ext_screen_log (company_id, user_id, mandate_id, kind, n_profiles, n_open, n_maybe, n_skip, created_at) '
                         'VALUES (?,?,?,?,?,?,?,?,?)', (co, uid, mid, 'ats-match', len(cards), cnt['open'], cnt['maybe'], cnt['skip'], now))
            conn.commit()
        except Exception:
            pass
        return jsonify({'ok': True, 'checked': len(out), 'failed': len(cards) - len(out), 'counts': cnt,
                        'results': [{'id': cid, 'verdict': x['verdict'], 'score': x['score'], 'reason': x.get('reason') or '',
                                     'flags': x.get('flags') or []} for cid, x in out.items()]})
    finally:
        conn.close()


# ══════════════════════════════════════════════════════════════════════════
#  Add to this job's pipeline (copy, or move from the pool)
# ══════════════════════════════════════════════════════════════════════════
def copy_into_mandate(conn, src, mid, note):
    """Create this person's record in mandate `mid`. Returns the new id."""
    core = _core()
    have = {r[1] for r in conn.execute('PRAGMA table_info(candidates)')}
    cols = [c for c in PROFILE_COLS if c in have]
    vals = [src[c] for c in cols]
    now = ts()
    extra = {'mandate_id': mid, 'stage': 'Screening', 'owner_id': src['owner_id'], 'created_at': now,
             'updated_at': now, 'copied_from': _person_key(src)}
    if 'created_by' in have:
        extra['created_by'] = int(real_user_id() or 0)
    cols += list(extra.keys())
    vals += list(extra.values())
    new_id = conn.execute(f"INSERT INTO candidates ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                          vals).lastrowid
    for w in conn.execute('SELECT company, designation, start_date, end_date, is_current, description, sort_order '
                          'FROM work_history WHERE candidate_id=?', (src['id'],)).fetchall():
        conn.execute('INSERT INTO work_history (candidate_id, company, designation, start_date, end_date, is_current, '
                     'description, sort_order) VALUES (?,?,?,?,?,?,?,?)', (new_id,) + tuple(w))
    try:                                                   # facet vectors (if that feature is on)
        fcols = [r[1] for r in conn.execute('PRAGMA table_info(candidate_vectors)') if r[1] not in ('id', 'candidate_id')]
        if fcols:
            conn.execute(f"INSERT INTO candidate_vectors (candidate_id, {','.join(fcols)}) "
                         f"SELECT ?, {','.join(fcols)} FROM candidate_vectors WHERE candidate_id=?", (new_id, src['id']))
    except Exception:
        pass
    conn.execute('INSERT INTO stage_history (candidate_id,from_stage,to_stage,note,created_at) VALUES (?,?,?,?,?)',
                 (new_id, '', 'Screening', note, now))
    if not src['embedding_vec']:
        try:
            core.queue_embedding_job(new_id, conn)
        except Exception:
            pass
    return new_id


def person_records(conn, company_id, cid):
    """Every record (one per job) of the person behind candidate `cid`."""
    r = conn.execute('SELECT id, copied_from FROM candidates WHERE id=? AND owner_id=?', (cid, company_id)).fetchone()
    if not r:
        return []
    root = _person_key(r)
    return conn.execute(
        "SELECT c.id, c.mandate_id, c.stage, c.updated_at, c.created_at, c.cv_path, m.role, m.client, m.status AS m_status "
        "FROM candidates c LEFT JOIN mandates m ON m.id=c.mandate_id "
        "WHERE c.owner_id=? AND (c.id=? OR c.copied_from=?) ORDER BY c.created_at, c.id",
        (company_id, root, root)).fetchall()


def place_in_job(conn, src, mid, note, central_mid=None, in_keys=None, in_phones=None):
    """Put the person `src` (a candidates row joined with m_status/m_role/m_client)
    on job `mid`, by the one rule every screen follows (Oct 2026):
      already there (same person or same phone)  -> 'already'
      sitting in the Central Database             -> MOVED onto the job ('moved')
      working on another job                      -> COPIED; stays on the old job ('copied')
    Returns (status, candidate id on `mid`). The caller commits."""
    core = _core()
    co = int(src['owner_id'] or 0)
    if central_mid is None:
        try:
            central_mid = int(core.get_or_create_central_mandate() or 0)
        except Exception:
            central_mid = 0
    if in_keys is None or in_phones is None:
        in_keys, in_phones = _people_in_mandate(conn, mid, co)
    ph = _digits(src['phone'])
    if _person_key(src) in in_keys or int(src['id']) in in_keys or (ph and ph in in_phones):
        root = _person_key(src)
        here = conn.execute('SELECT id FROM candidates WHERE mandate_id=? AND owner_id=? AND (id=? OR copied_from=? OR id=?) '
                            'LIMIT 1', (mid, co, root, root, int(src['id']))).fetchone()
        return 'already', (here['id'] if here else None)
    if int(src['mandate_id'] or 0) == central_mid or (src['m_status'] or '') == 'central' or not src['mandate_id']:
        conn.execute('UPDATE candidates SET mandate_id=?, stage=?, updated_at=? WHERE id=?',
                     (mid, 'Screening', ts(), src['id']))
        conn.execute('INSERT INTO stage_history (candidate_id,from_stage,to_stage,note,created_at) VALUES (?,?,?,?,?)',
                     (src['id'], src['stage'] or '', 'Screening', note + ' — picked from Central Database', ts()))
        new_id, how = int(src['id']), 'moved'
    else:
        frm = (src['m_role'] or 'another job') + (' (' + src['m_client'] + ')' if src['m_client'] else '')
        new_id = copy_into_mandate(conn, src, mid, note + ' — copied from ' + frm + ', stage there: ' + (src['stage'] or '-'))
        how = 'copied'
    in_keys.add(_person_key(src))
    if ph:
        in_phones.add(ph)
    return how, new_id


def load_src(conn, company_id, cid):
    return conn.execute('SELECT c.*, m.status AS m_status, m.role AS m_role, m.client AS m_client FROM candidates c '
                        'LEFT JOIN mandates m ON m.id=c.mandate_id WHERE c.id=? AND c.owner_id=?',
                        (cid, company_id)).fetchone()


def _add_people(conn, co, m, ids, scores):
    """Put people on the job `m` (a mandates row the user may write to)."""
    from modules.access import can_see_candidate
    core, mid = _core(), m['id']
    central_mid = 0
    try:
        central_mid = int(core.get_or_create_central_mandate() or 0)
    except Exception:
        pass
    in_keys, in_phones = _people_in_mandate(conn, mid, co)
    job = (m['role'] or '') + (' (' + m['client'] + ')' if m['client'] else '')
    results = []
    for raw in ids[:MAX_ADD]:
        try:
            cid = int(raw)
        except (TypeError, ValueError):
            continue
        src = load_src(conn, co, cid)
        if not src or not can_see_candidate(conn, cid):
            results.append({'id': cid, 'status': 'not_found'})
            continue
        sc = scores.get(str(cid))
        note = 'Added from Matching Candidates' + (f' ({sc}% match)' if sc not in (None, '') else '')
        ra_why = next((x['reason'] for k, x in ra_suggest.marks(conn, co, mid).items() if k in (cid, _person_key(src))), '')
        if ra_why:
            note += '. RA suggested: ' + ra_why
        how, new_id = place_in_job(conn, src, mid, note, central_mid, in_keys, in_phones)
        if how == 'already':
            results.append({'id': cid, 'status': 'already_in_job'})
            continue
        if ra_why:
            ra_suggest.decide(conn, co, mid, src, 'added')
        conn.commit()
        try:
            core.log_candidate_event(new_id, 'note', f'{note}: {job}')
        except Exception:
            pass
        results.append({'id': cid, 'status': how, 'new_id': new_id})
    added = sum(1 for r in results if r['status'] in ('copied', 'moved'))
    return jsonify({'ok': True, 'added': added, 'results': results})


@bp.route('/mandate/<int:mid>/add', methods=['POST'])
@login_required
def mandate_add(mid):
    from modules.access import can_see_mandate
    co = _cid()
    d = request.get_json(silent=True) or {}
    ids = d.get('candidate_ids') or []
    scores = d.get('scores') or {}
    if not isinstance(ids, list) or not ids:
        return _err('candidate_ids required')
    conn = get_db()
    try:
        m = conn.execute("SELECT id, role, client, status FROM mandates WHERE id=? AND owner_id=?", (mid, co)).fetchone()
        if not m or (m['status'] or '') == 'central':
            return _err('Not found', 404)
        if not can_see_mandate(conn, mid, write=True):
            return _err('Not found', 404)
        return _add_people(conn, co, m, ids, scores)
    finally:
        conn.close()


@bp.route('/mandate/<int:mid>/suggestion/<int:sid>', methods=['POST'])
@login_required
def decide_suggestion(mid, sid):
    """The recruiter answers one "RA suggested" mark of their own job:
    {action: 'add' | 'not_fit' | 'undo', reason?, score?}.
    It names the suggestion and not a person, so it works for people in the
    Central Database too, and only for people RA suggested for this job."""
    d = request.get_json(silent=True) or {}
    act, co = d.get('action'), _cid()
    if act not in ('add', 'not_fit', 'undo'):
        return _err('action must be add, not_fit or undo')
    from modules.access import can_see_mandate
    conn = get_db()
    try:
        r = conn.execute('SELECT candidate_id FROM ra_suggestions WHERE id=? AND company_id=? AND mandate_id=? AND status=?',
                         (sid, co, mid, 'not_fit' if act == 'undo' else 'open')).fetchone()
        m = conn.execute('SELECT id, role, client, status FROM mandates WHERE id=? AND owner_id=?', (mid, co)).fetchone()
        if not m or (m['status'] or '') == 'central' or not can_see_mandate(conn, mid, write=True):
            return _err('Not found', 404)
        if not r:
            return _err('This suggestion was answered or taken back already. Reload the list.', 409)
        cid = r['candidate_id']
        if act == 'add':
            return _add_people(conn, co, m, [cid], {str(cid): d.get('score')})
        reason = re.sub(r'\s+', ' ', str(d.get('reason') or '')).strip()[:300]
        if not _set_fit(conn, co, mid, cid, 'no' if act == 'not_fit' else 'clear', reason):
            return _err('Not found', 404)
        return jsonify({'ok': True, 'candidate_id': cid})
    finally:
        conn.close()
