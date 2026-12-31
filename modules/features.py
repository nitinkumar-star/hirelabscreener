"""
Features: install / uninstall parts of the ATS  (Settings -> Features, Dec 2026)

Two switches per feature:
  * each user installs / uninstalls it for themselves (only their own menu changes);
  * a company admin turns it on / off for the whole company.
Everything is installed until somebody changes it, so a new feature shows up by itself.

What a switch does NOT do:
  * It never deletes or stops anything. Syncs, reminders and the Claude connector
    keep working and the data is there again when the feature is installed again.
  * It never gives access. Who may see which data is decided only by
    modules/access.py (recruiters: their own jobs and candidates); a feature a
    recruiter may not use is not even listed for them here.

  GET  /api/features                  the list, with the caller's own choices only
  POST /api/features/<key>            {installed: bool}   for the caller
  POST /api/features/<key>/company    {on: bool}          company admin, everyone
  POST /api/features/menu             {item, hidden}      move a menu item of the caller into "More" or back

Hidden is not uninstalled: a hidden item is still in the menu, inside "More", and works as before.

GET /api/workspace carries hidden_features / company_off_features / more_items (sidebar ids), so
the app and the separate pages (modules/app_nav.py) draw the menu without a new call.
"""

import os
import re

from flask import Blueprint, Response, jsonify, request, session

from modules import register_migration
from modules.shared import (effective_company_id, get_db, is_company_admin, log_activity,
                            login_required, real_user_id, ts)

bp = Blueprint('features', __name__, url_prefix='/api/features')
pages = Blueprint('features_pages', __name__)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Always there: Home, Mandates, Tasks, Talent, Settings, Admin Panel, and
# "Joining calls" (it shows by itself only to a person who has such calls).
CORE = {'sb-home', 'sb-jobs', 'sb-tasks', 'sb-central', 'sb-gear', 'sb-admin', 'sb-joining'}

# (key = the sidebar id without "sb-", group, what it does)
FEATURES = [
    ('calldesk', 'Talk to people', "Your calls for today with their deadlines and results."),
    ('wainbox', 'Talk to people', "WhatsApp chats with your candidates."),
    ('email', 'Talk to people', "Your mailbox inside the ATS: read, reply and link e-mails to candidates."),
    ('teamchat', 'Talk to people', "Channels and messages with your team, and the Chat button on every page."),
    ('schedule', 'Talk to people', "Share your free slots; candidates and clients book a time."),
    ('screen', 'Find candidates', "Screen a Naukri search page and see whom to open first."),
    ('radesk', 'Find candidates', "Research Agent: search strings, rules and coverage of each job."),
    ('nmap', 'Find candidates', "People seen on Naukri, by function, product and city."),
    ('talentpool', 'Find candidates', "Your database in segments, with how fresh each CV is."),
    ('reengage', 'Find candidates', "Every 6 months candidates get an e-mail to update their profile."),
    ('hotlist', 'Find candidates', "Whom to call today, ranked by how engaged each person is."),
    ('crm', 'Clients and market', "Your clients: companies, contacts and conversations."),
    ('invoicing', 'Clients and market', "GST invoices, payments, expenses and profit."),
    ('talentmap', 'Clients and market', "Everyone you know at one company, side by side."),
    ('marketintel', 'Clients and market', "What candidates and clients say about the market."),
    ('newsletter', 'Clients and market', "A monthly newsletter to your talent segments."),
    ('orgmap', 'Clients and market', "The reporting lines of a company."),
    ('memory', 'Team and learning', "Shared business notes for the team and Claude."),
    ('ma', 'Team and learning', "Memory Agent: open points, joining calls and money points."),
    ('reasons', 'Team and learning', "People who left the pipeline without a written reason."),
    ('teamactivity', 'Team and learning', "Who worked when, and stage moves by recruiter."),
    ('learning', 'Team and learning', "Electrical industry explorer, glossary and call kit."),
    ('academy', 'Team and learning', "Every feature explained, and a place to ask questions."),
]
KEYS = {f[0] for f in FEATURES}
# What a user may move into "More": every feature, and these three. Home and Settings always stay in sight.
CAN_HIDE = KEYS | {'jobs', 'tasks', 'central'}

# Menu items hidden from recruiters by the app itself, besides those marked rs-hide
RECRUITER_NEVER = {'crm', 'invoicing', 'orgmap'}


@register_migration
def migrate(conn):
    # user_id 0 = the company's own switch. No row = installed.
    conn.execute('''CREATE TABLE IF NOT EXISTS feature_choices (
        company_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL DEFAULT 0,
        feature TEXT NOT NULL,
        installed INTEGER NOT NULL DEFAULT 1,
        updated_by INTEGER DEFAULT 0,
        updated_at TEXT DEFAULT '',
        PRIMARY KEY (company_id, user_id, feature)
    )''')
    # A row = this user keeps this menu item inside "More".
    conn.execute('''CREATE TABLE IF NOT EXISTS menu_more (
        company_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        item TEXT NOT NULL,
        updated_at TEXT DEFAULT '',
        PRIMARY KEY (company_id, user_id, item)
    )''')


def _available():
    """{key: menu name} of the features this person can have at all."""
    from modules import app_nav, access
    names = {i['id'][3:]: i for i in app_nav.menu()['items']}
    scoped = access.is_scoped()
    hidden = set()
    try:
        from modules.shared import _core
        core = _core()
        if core.workspace_mode() == 'corporate':
            hidden |= set(core.AGENCY_ONLY_MODULES)
    except Exception:
        pass
    out = {}
    for key, _group, _doc in FEATURES:
        it = names.get(key)
        if not it or key in hidden or (scoped and (it['rs_hide'] or key in RECRUITER_NEVER)):
            continue
        out[key] = it['title']
    if 'orgmap' in out:                       # a paid add-on
        from modules.orgmap import _orgmap_allowed
        if not _orgmap_allowed():
            out.pop('orgmap')
    if 'marketintel' in out:                  # it has its own switch in Settings -> Insight capture
        from modules.insight_market import market_on
        conn = get_db()
        try:
            if not market_on(conn, int(effective_company_id() or 0)):
                out.pop('marketintel')
        finally:
            conn.close()
    return out


def _off(conn, co, uid):
    """(keys off for the company, keys this user uninstalled)"""
    company, mine = set(), set()
    for r in conn.execute('SELECT user_id, feature FROM feature_choices WHERE company_id=? AND user_id IN (0,?) '
                          'AND installed=0', (co, uid)):
        (mine if r['user_id'] else company).add(r['feature'])
    return company & KEYS, mine & KEYS


def menu_state():
    """For GET /api/workspace. Never breaks the start of the app: on an error nothing is hidden."""
    empty = {'hidden_features': [], 'company_off_features': [], 'more_items': []}
    try:
        uid = int(real_user_id() or 0)
        if not uid:
            return empty
        conn = get_db()
        try:
            co = int(effective_company_id() or 0)
            company, mine = _off(conn, co, uid)
            more = {r['item'] for r in conn.execute('SELECT item FROM menu_more WHERE company_id=? AND user_id=?', (co, uid))}
        finally:
            conn.close()
        return {'more_items': sorted('sb-' + k for k in more & CAN_HIDE),
                'hidden_features': sorted('sb-' + k for k in company | mine),
                'company_off_features': sorted('sb-' + k for k in company)}
    except Exception as e:
        print('[features] menu state skipped: %s' % e)
        return empty


@bp.route('', methods=['GET'])
@login_required
def list_features():
    """Features of the ATS, and which of them the caller has installed."""
    names = _available()
    conn = get_db()
    try:
        company, mine = _off(conn, int(effective_company_id() or 0), int(real_user_id() or 0))
    finally:
        conn.close()
    return jsonify({'ok': True, 'is_admin': bool(is_company_admin()), 'features': [
        {'key': k, 'name': names[k], 'group': grp, 'about': doc, 'installed': k not in mine, 'company_on': k not in company}
        for k, grp, doc in FEATURES if k in names]})


def _save(co, uid, key, installed):
    conn = get_db()
    try:
        conn.execute('INSERT INTO feature_choices (company_id, user_id, feature, installed, updated_by, updated_at) '
                     'VALUES (?,?,?,?,?,?) ON CONFLICT(company_id, user_id, feature) DO UPDATE SET '
                     'installed=excluded.installed, updated_by=excluded.updated_by, updated_at=excluded.updated_at',
                     (co, uid, key, 1 if installed else 0, int(real_user_id() or 0), ts()))
        conn.commit()
    finally:
        conn.close()


@bp.route('/menu', methods=['POST'])
@login_required
def set_more():
    """{item: 'sb-email', hidden: true/false}: only the caller's own menu."""
    d = request.get_json(silent=True) or {}
    item = str(d.get('item') or '')
    key = item[3:] if item.startswith('sb-') else ''
    if key not in CAN_HIDE or (key in KEYS and key not in _available()):
        return jsonify({'error': 'This menu item cannot be hidden.'}), 404
    if not isinstance(d.get('hidden'), bool):
        return jsonify({'error': 'Say hidden: true or false.'}), 400
    co, uid = int(effective_company_id() or 0), int(real_user_id() or 0)
    conn = get_db()
    try:
        if d['hidden']:
            conn.execute('INSERT OR REPLACE INTO menu_more (company_id, user_id, item, updated_at) VALUES (?,?,?,?)', (co, uid, key, ts()))
        else:
            conn.execute('DELETE FROM menu_more WHERE company_id=? AND user_id=? AND item=?', (co, uid, key))
        conn.commit()
    finally:
        conn.close()
    return jsonify(dict(menu_state(), ok=True))


@bp.route('/<key>', methods=['POST'])
@login_required
def set_mine(key):
    """{installed: true/false}: only for the caller. A user id in the body is ignored."""
    d = request.get_json(silent=True) or {}
    if key not in _available():
        return jsonify({'error': 'This feature is not available for your account.'}), 404
    if not isinstance(d.get('installed'), bool):
        return jsonify({'error': 'Say installed: true or false.'}), 400
    co, uid = int(effective_company_id() or 0), int(real_user_id() or 0)
    conn = get_db()
    try:
        company, _mine = _off(conn, co, uid)
    finally:
        conn.close()
    if d['installed'] and key in company:
        return jsonify({'error': 'Your admin has turned this feature off for the company.'}), 409
    _save(co, uid, key, d['installed'])
    return jsonify(dict(menu_state(), ok=True))


@bp.route('/<key>/company', methods=['POST'])
@login_required
def set_company(key):
    """{on: true/false}: for everybody in the company. Company admins only."""
    if not is_company_admin():
        return jsonify({'error': 'Only an admin can change this for the company.'}), 403
    d = request.get_json(silent=True) or {}
    names = _available()
    if key not in names:
        return jsonify({'error': 'Feature not found.'}), 404
    if not isinstance(d.get('on'), bool):
        return jsonify({'error': 'Say on: true or false.'}), 400
    _save(int(effective_company_id() or 0), 0, key, d['on'])
    log_activity('features.company', '%s turned %s for the company' % (names[key], 'on' if d['on'] else 'off'))
    return jsonify(dict(menu_state(), ok=True))


# ── The separate pages of a feature that is off for the company ─────────────
def _page_features():
    """{'/call-desk': 'calldesk', ...} from the main sidebar's own links."""
    from modules import app_nav
    m = {i['href']: i['id'][3:] for i in app_nav.menu()['items'] if re.match(r'^/[a-z]', i['href'])}
    m['/finance'] = 'invoicing'
    return {p: k for p, k in m.items() if k in KEYS}


@bp.before_app_request
def _company_off_page():
    if request.method != 'GET' or not session.get('user_id'):
        return None
    path = (request.path or '').rstrip('/')
    if path.count('/') != 1 or '.' in path:
        return None
    try:
        key = _page_features().get(path)
        if not key or 'sb-' + key not in menu_state()['company_off_features']:
            return None
    except Exception as e:
        print('[features] page check skipped: %s' % e)
        return None
    return Response('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                    '<title>Feature off</title></head><body style="font-family:system-ui,sans-serif;background:#f8fafc;color:#0f172a;padding:15vh 24px;text-align:center">'
                    '<h1 style="font-size:20px">This feature is off for your company</h1>'
                    '<p style="color:#475569">An admin can turn it on again in Settings, Features. No data was deleted.</p>'
                    '<a href="/" target="_top" style="color:#0f766e;font-weight:600">Back to HireLab</a></body></html>',
                    status=403, mimetype='text/html')


@pages.route('/features-ui.js')
def features_js():
    with open(os.path.join(ROOT, 'features-ui.js'), encoding='utf-8') as fh:
        return Response(fh.read(), mimetype='application/javascript', headers={'Cache-Control': 'no-cache'})
