"""
Client effort report of a job (Research Agent, Wave 3B). Company admins only.

One page in English for the client: what was done, in numbers.
  GET /api/ra/mandate/<id>/client-report        ?from= &to= &hide=<company>|<company>
        {"report": what the client may see, "for_admin": warnings and the list of companies}
  GET /api/ra/mandate/<id>/client-report/page   the same report as a page to print or save as PDF

The page is made from "report" and nothing else. report is built field by field
in client_view(), so search strings, rules, notes, budget, costs and names of
people cannot get into it. Nothing is ever sent to the client from here.

Numbers are counted from saved data and never estimated:
  * a person counts once; two records that are "possibly the same" count as one
  * the number of searches is left out when a screening in the period has no string
  * people on the pipeline count from the day they came to THIS job
"""

import datetime
import html
import json
import re

from flask import Blueprint, Response, jsonify, request

from modules import match_text as mt
from modules.ra_notes import company_key, job
from modules.ra_search import RUN, Bad, _admin
from modules.shared import effective_company_id, get_db, is_company_admin, login_required, ts

bp = Blueprint('ra_report', __name__, url_prefix='/api/ra')

SUBMITTED = {'shared with client', 'interview inprocess', 'client rejected on paper', 'client rejected after interview', 'offered', 'placed', 'joined'}
SHORTLISTED = SUBMITTED | {'interested', 'updated cv awaited'}
NO_COMPANY = re.compile(r'\b(freelanc\w*|self employed|unemployed|not working|not mentioned|confidential|proprietor|own business)\b', re.I)
REASONS = {'function': 'Different kind of work', 'industry': 'Different industry or products', 'skills': 'Key skills missing',
           'experience': 'Experience outside the range', 'salary': 'Salary above the range', 'location': 'Location',
           'employer': 'Current employer not suitable', 'other': 'Another requirement of the role not met'}
SHOW_COMPANIES, SHOW_CITIES, SHOW_REASONS = 15, 12, 5


# ══════════════════════════════════════════════════════════════════════════
#  Counting
# ══════════════════════════════════════════════════════════════════════════
def reason_kind(card):
    """Why a skipped card did not fit, as one broad group. The AI's own words are never used."""
    r = str(card.get('reason') or '')
    for start, kind in (('Current company is on the avoid list', 'employer'), ('CTC above budget', 'salary'),
                        ('Breaks your rule', 'other'), ('Wrong kind of role', 'function')):
        if r.startswith(start):
            return kind
    p = card.get('parts') if isinstance(card.get('parts'), dict) else {}
    lost = {}
    for k, part, full, weight in (('function', 'role', 4, 7), ('industry', 'domain', 4, 6), ('skills', 'core', 3, 6),
                                  ('experience', 'exp', 8, 1), ('location', 'location', 5, 1), ('salary', 'ctc', 5, 1)):
        if isinstance(p.get(part), (int, float)):
            lost[k] = (full - p[part]) * weight
    best = max(lost, key=lost.get) if lost else ''
    return best if best and lost[best] > 0 else ''


def _screened(conn, co, mid, a, b):
    """{person: latest sighting} in the period. Records that may be the same person share one entry."""
    out = {}
    for r in conn.execute('SELECT s.run_id, s.card_no, s.verdict, p.id, p.maybe_same_as, p.name_key, p.company, p.location FROM ra_sightings s '
                          'JOIN ra_people p ON p.id=s.person_id WHERE s.company_id=? AND s.mandate_id=? AND substr(s.seen_at,1,10) BETWEEN ? AND ? '
                          'ORDER BY s.run_id, s.card_no', (co, mid, a, b)):
        out[r['maybe_same_as'] or r['id']] = r
    return out


def _reasons(conn, people):
    runs, out, unknown = {}, {}, 0
    for r in people.values():
        if r['verdict'] == 'skip':
            runs.setdefault(r['run_id'], []).append(r['card_no'])
    for rid, nos in runs.items():                          # one batch in memory at a time
        x = conn.execute('SELECT cards FROM ext_screen_runs WHERE id=?', (rid,)).fetchone()
        cards = json.loads(x['cards'] or '[]') if x else []
        for n in nos:
            k = reason_kind(cards[n]) if n < len(cards) else ''
            if k:
                out[k] = out.get(k, 0) + 1
            else:
                unknown += 1
    return out, unknown


def _companies(conn, co, m, people):
    """[(name, people)] without the client, its group and the avoid list."""
    r = conn.execute('SELECT profile FROM mandate_job_profile WHERE company_id=? AND mandate_id=?', (co, m['id'])).fetchone()
    try:
        c = json.loads(r['profile'] or '{}').get('companies') if r else {}
    except ValueError:
        c = {}
    c = mt.resolve_companies(c, m['client'] or '')
    never = c['avoid'] + c['group'] + ([m['client']] if m['client'] else [])
    groups = {}
    for p in people.values():
        name = p['company'] or ''
        key = company_key(name)
        if len(key) < 2 or NO_COMPANY.search(name) or key == p['name_key']:
            continue
        g = groups.setdefault(key, {})
        g[name] = g.get(name, 0) + 1
    out = []
    for g in groups.values():
        name = max(g, key=g.get)
        if not any(mt.same_company(name, x) or mt.same_company(x, name) for x in never):
            out.append((name, sum(g.values())))
    return sorted(out, key=lambda x: (-x[1], x[0].lower()))


def _cities(people):
    n = {}
    for p in people.values():
        for c in mt.Places(p['location']).cities:
            if c in mt._STATE_OF or c in mt.NCR:           # known places only, so card noise is not a city
                n[c] = n.get(c, 0) + 1
    return [c.title() if c != 'ncr' else 'NCR' for c, _x in sorted(n.items(), key=lambda x: (-x[1], x[0]))]


def reached(conn, co, mid):
    """[(person, stages, moved)] for the people on this job now. stages: [(stage, day or '')] reached
    on THIS job, the present one included. moved: came from another job and still has its old stage."""
    hist = {}
    for h in conn.execute('SELECT h.candidate_id, h.to_stage, h.note, h.created_at FROM stage_history h JOIN candidates c ON c.id=h.candidate_id '
                          'WHERE c.mandate_id=? AND c.owner_id=? ORDER BY h.id', (mid, co)):
        if (h['note'] or '').startswith('Moved from "'):
            hist[h['candidate_id']] = [True]
        else:
            hist.setdefault(h['candidate_id'], [False]).append(((h['to_stage'] or '').strip().lower(), (h['created_at'] or '')[:10]))
    out = []
    for c in conn.execute('SELECT id, name, company, stage FROM candidates WHERE mandate_id=? AND owner_id=?', (mid, co)).fetchall():
        rows, now = hist.get(c['id'], [False]), (c['stage'] or '').strip().lower()
        stages = [x for x in rows[1:] if x[0]]
        there = any(s == now for s, _d in stages)
        if not there and not rows[0]:
            stages.append((now, ''))
        out.append((c, stages, now if rows[0] and not there else ''))
    return out


def _pipeline(conn, co, m, a, b):
    """People of this job who reached a stage in the period, counted from the day they came to this job."""
    out = {'shortlisted': 0, 'submitted': 0, 'undated': 0, 'moved_in': 0}
    first = []
    for _c, reached_, old in reached(conn, co, m['id']):
        undated = moved = False
        for key, stages in (('shortlisted', SHORTLISTED), ('submitted', SUBMITTED)):
            days = [d for s, d in reached_ if s in stages and d]
            if days:
                first.append(min(days))
                out[key] += a <= min(days) <= b
            elif any(s in stages for s, _d in reached_):
                undated = True
                out[key] += 1
            elif old in stages:
                moved = True                               # the stage comes from the other job
        out['undated'] += undated
        out['moved_in'] += moved
    out['moved_out'] = conn.execute("SELECT COUNT(DISTINCT h.candidate_id) FROM stage_history h JOIN candidates c ON c.id=h.candidate_id "
                                    'WHERE c.owner_id=? AND c.mandate_id<>? AND instr(h.note, ?)=1',
                                    (co, m['id'], 'Moved from "%s" to "' % (m['role'] or ''))).fetchone()[0]
    return out, min(first) if first else ''


# ══════════════════════════════════════════════════════════════════════════
#  The report
# ══════════════════════════════════════════════════════════════════════════
def _day(v, name):
    if not v:
        return ''
    try:
        return datetime.date.fromisoformat(str(v)).isoformat()
    except ValueError:
        raise Bad('"%s" must be a date such as 2026-12-31.' % name)


def _agency(conn, co):
    r = conn.execute('SELECT name FROM companies WHERE id=?', (co,)).fetchone()
    return (r['name'] if r else '') or ''


def client_view(**k):
    """Everything the client may see. A new number has to be added here by hand."""
    out = {f: k[f] for f in ('agency', 'client', 'role', 'location', 'period_from', 'period_to', 'prepared_on')}
    for f in ('searches', 'people_reviewed', 'shortlisted', 'submitted', 'companies_covered', 'cities_covered'):
        if isinstance(k.get(f), int):                      # None = not known, so it is left out
            out[f] = k[f]
    out['company_names'] = list(k['company_names'])
    out['city_names'] = list(k['city_names'])
    out['reasons'] = [{'reason': REASONS[r], 'people': n} for r, n in k['reasons'] if r in REASONS]
    return out


def build(conn, co, mid, args):
    job(conn, co, mid)
    m = conn.execute('SELECT id, role, client, location FROM mandates WHERE id=? AND owner_id=?', (mid, co)).fetchone()
    today = ts()[:10]
    a, b = _day(args.get('from'), 'from'), _day(args.get('to'), 'to') or today
    if not a:
        days = [conn.execute('SELECT MIN(created_at) FROM ext_screen_runs WHERE company_id=? AND mandate_id=?', (co, mid)).fetchone()[0],
                conn.execute("SELECT MIN(searched_at) FROM ra_strings WHERE company_id=? AND mandate_id=? AND searched_at<>''", (co, mid)).fetchone()[0],
                _pipeline(conn, co, m, '', '')[1]]
        a = min([d[:10] for d in days if d] or [b])
    if a > b:
        raise Bad('The first day of the period is after the last day.')

    people = _screened(conn, co, mid, a, b)
    pipe, _first = _pipeline(conn, co, m, a, b)
    reasons, no_reason = _reasons(conn, people)
    comps, cities = _companies(conn, co, m, people), _cities(people)
    hide = {company_key(x) for x in str(args.get('hide') or '').split('|') if x.strip()}
    shown = [c for c in comps if company_key(c[0]) not in hide]

    P = 'FROM ext_screen_runs WHERE company_id=? AND mandate_id=? AND substr(created_at,1,10) BETWEEN ? AND ?'
    q = (co, mid, a, b)
    unrecorded = conn.execute('SELECT COUNT(DISTINCT group_id) ' + P + ' AND COALESCE(string_id,0)=0', q).fetchone()[0]
    loading = conn.execute("SELECT COUNT(*) " + P + " AND NOT EXISTS (SELECT 1 FROM ra_runs_done d WHERE d.run_id=ext_screen_runs.id AND d.done_at<>'failed')", q).fetchone()[0]
    # a string counts when it was marked as searched in the period, also if it was searched again later
    searches = conn.execute("SELECT COUNT(DISTINCT s.id) FROM ra_strings s JOIN ra_string_events e ON e.string_id=s.id AND e.event='searched' "
                            'WHERE s.company_id=? AND s.mandate_id=? AND s.status IN (?,?) AND substr(e.created_at,1,10) BETWEEN ? AND ?',
                            (co, mid) + RUN + (a, b)).fetchone()[0]
    records = conn.execute('SELECT COUNT(DISTINCT person_id) FROM ra_sightings WHERE company_id=? AND mandate_id=? AND substr(seen_at,1,10) BETWEEN ? AND ?', q).fetchone()[0]

    warn = []
    if unrecorded:
        warn.append('%d screenings in this period have no recorded search string, so the number of searches is left out of the client page. '
                    'Recorded searches: %d. Link the screenings in Search history to complete it.' % (unrecorded, searches))
    if loading:
        warn.append('%d saved batches are not counted yet or could not be read, so more people were reviewed than shown.' % loading)
    if records > len(people):
        warn.append('%d records may be the same person as another one. They are counted once: %d people, not %d.' % (records - len(people), len(people), records))
    if pipe['undated']:
        warn.append('%d people on the pipeline have no date for their stage. They are counted in every period.' % pipe['undated'])
    if pipe['moved_in']:
        warn.append('%d people were moved here from another job with their old stage. They are not counted until their stage changes on this job.' % pipe['moved_in'])
    if pipe['moved_out']:
        warn.append('%d people were moved from a job with this title to another job. They are not counted here.' % pipe['moved_out'])
    if no_reason:
        warn.append('For %d skipped people no reason was saved. They are not in the list of reasons.' % no_reason)
    if not people:
        warn.append('No screened people in this period, so the client page has no review numbers.')

    known = bool(people)
    report = client_view(
        agency=_agency(conn, co), client=m['client'] or '', role=m['role'] or '', location=m['location'] or '', period_from=a, period_to=b, prepared_on=today,
        searches=searches if searches and not unrecorded else None, people_reviewed=len(people) if known else None,
        shortlisted=pipe['shortlisted'], submitted=pipe['submitted'], companies_covered=len(shown) if known else None, cities_covered=len(cities) if known else None,
        company_names=[c[0] for c in shown[:SHOW_COMPANIES]], city_names=cities[:SHOW_CITIES],
        reasons=sorted(reasons.items(), key=lambda x: -x[1])[:SHOW_REASONS])
    return report, {'warnings': warn, 'companies': [{'name': n, 'people': c, 'shown': company_key(n) not in hide} for n, c in comps[:SHOW_COMPANIES + len(hide)]]}


@bp.route('/mandate/<int:mid>/client-report', methods=['GET'])
@_admin
def read(conn, co, mid):
    """Client effort report of one mandate in numbers, and warnings for the admin about what is missing."""
    report, admin = build(conn, co, mid, request.args)
    return {'report': report, 'for_admin': admin}


# ══════════════════════════════════════════════════════════════════════════
#  The page (gets the report only)
# ══════════════════════════════════════════════════════════════════════════
_CSS = '''@page{size:A4;margin:14mm}*{box-sizing:border-box}body{font:14px/1.5 "DM Sans",system-ui,Arial,sans-serif;color:#1d2939;margin:0;background:#f5f6f8}
main{max-width:800px;margin:24px auto;background:#fff;padding:36px 40px;border-radius:12px}h1{font-size:23px;line-height:1.25;margin:4px 0 2px;color:#101828}
h2{font-size:14.5px;margin:24px 0 6px;color:#101828}.s{color:#667085;font-size:13px}.n{display:grid;grid-template-columns:repeat(3,1fr);gap:18px 24px;margin:24px 0 0;border-top:2px solid #0f766e;padding-top:18px}
.n b{display:block;font-size:26px;line-height:1.15;color:#0f766e;font-variant-numeric:tabular-nums}.n span{font-size:13px;color:#475467}
table{width:100%;border-collapse:collapse}td{padding:5px 0;border-bottom:1px solid #eaecf0}td:last-child{text-align:right;font-variant-numeric:tabular-nums}
p{margin:4px 0;overflow-wrap:anywhere}footer{margin-top:26px;font-size:12px;color:#667085}.bar{max-width:800px;margin:18px auto -8px;text-align:right}
button{font:inherit;font-weight:600;border:0;border-radius:8px;background:#0f766e;color:#fff;padding:9px 16px;cursor:pointer}
@media(max-width:600px){main{margin:12px;padding:22px 18px}.n{grid-template-columns:repeat(2,1fr)}.bar{margin:12px 12px 0}}
@media print{body{background:#fff}main{margin:0;padding:0;max-width:none}.bar{display:none}}'''


def _long_day(d):
    x = datetime.date.fromisoformat(d)
    return '%d %s' % (x.day, x.strftime('%B %Y'))


def page(r):
    e = lambda x: html.escape(str(x))
    num = [('people_reviewed', 'people reviewed'), ('shortlisted', 'shortlisted'), ('submitted', 'submitted to you'), ('searches', 'searches run'),
           ('companies_covered', 'companies covered'), ('cities_covered', 'cities covered')]
    one = lambda n, t: t if n != 1 else t.replace('people', 'person').replace('searches', 'search').replace('companies', 'company').replace('cities', 'city')
    more = lambda names, total: e(', '.join(names)) + (' and %d more' % (total - len(names)) if total > len(names) else '')
    out = ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>', e('Search report, ' + r['role']),
           '</title><style>', _CSS, '</style></head><body><div class="bar"><button onclick="window.print()">Print or save as PDF</button></div><main>',
           '<div class="s">Search report', e(' for ' + r['client']) if r['client'] else '', '</div><h1>', e(r['role']), '</h1><div class="s">',
           e(r['location'] + ' | ') if r['location'] else '', e(_long_day(r['period_from'])), ' to ', e(_long_day(r['period_to'])), '</div><div class="n">']
    out += ['<div><b>%s</b><span>%s</span></div>' % (format(r[k], ','), one(r[k], t)) for k, t in num if k in r]
    out.append('</div>')
    if r['company_names']:
        out += ['<h2>Companies covered</h2><p>', more(r['company_names'], r['companies_covered']), '</p>']
    if r['city_names']:
        out += ['<h2>Cities covered</h2><p>', more(r['city_names'], r['cities_covered']), '</p>']
    if r['reasons']:
        out += ['<h2>Main reasons people did not fit</h2><table>'] + ['<tr><td>%s</td><td>%s %s</td></tr>' % (e(x['reason']), format(x['people'], ','), one(x['people'], 'people')) for x in r['reasons']] + ['</table>']
    out += ['<footer>', '' if 'people_reviewed' not in r else 'Each person is counted once. Companies and cities are those of the people reviewed. ',
            'Prepared' + (' by ' + e(r['agency']) if r['agency'] else ''), ' on ', e(_long_day(r['prepared_on'])), '.</footer></main></body></html>']
    return ''.join(out)


@bp.route('/mandate/<int:mid>/client-report/page', methods=['GET'])
@login_required
def show(mid):
    if not is_company_admin():
        return jsonify({'ok': False, 'error': 'Only a company admin can use the Research Agent.'}), 403
    conn = get_db()
    try:
        report, _admin_part = build(conn, effective_company_id(), mid, request.args)
    except Bad as x:
        return jsonify({'ok': False, 'error': str(x)}), x.code
    finally:
        conn.close()
    return Response(page(report), mimetype='text/html', headers={'Cache-Control': 'no-store'})
