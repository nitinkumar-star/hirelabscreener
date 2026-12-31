"""
RecruitOS modular extensions.

Each new platform module (CRM, Business Development, Billing, etc.) lives in its
own file inside this package as a Flask Blueprint. This keeps the original ATS
(server.py) untouched while letting the platform grow into many independent,
testable modules that all share ONE database, ONE login and ONE activity
timeline.

Design contract for every module in this package:
  - It exposes a Blueprint named `bp`.
  - It NEVER imports heavy state at module load time; it calls shared helpers
    (get_db, current_user, ...) lazily via `modules.shared` so there is no
    circular-import problem with server.py.
  - It registers its own tables through `register_migration(fn)` so the schema
    is created/updated on startup alongside the core tables.
  - Every create/update/delete writes to the universal activity + audit log.

`register_all(app)` is called once from server.py to mount every module.
"""

from importlib import import_module

# Modules to mount, in load order. Add new module filenames here (without .py).
_MODULE_NAMES = [
    'access',          # recruiter access guard + multi-recruiter assignment (load first)
    'tenant_guard',    # company guard: an id in the URL must belong to the caller's company (+ suspended agencies)
    'mail_identity',   # per-recruiter Gmail + signature
    'google_mail',     # "Connect with Google": user's Gmail without an App Password
    'mcp_catalog',     # read-only API catalogue for the Claude connector (mcp_server.py)
    'embed_google',    # moves the profile AI to Google and back, one company at a time (main admin)
    'embed_trial',     # Google AI trial: old and new profile AI side by side on 50 people (main admin)
    'screen_runs',     # Naukri Screener analyses kept for export / checking with Claude
    'ra_search',       # Research Agent: search history (numbered Naukri strings, results, new / repeat people)
    'ra_rules',        # Research Agent: rule book (all positions, family, position) the screening AI reads
    'ra_notes',        # Research Agent: research note and next action of a job
    'ra_coverage',     # Research Agent: coverage sheet of a family (tried / not tried)
    'ra_desk',         # Research Agent: RA tab and RA Desk
    'ra_report',       # Research Agent: client effort report (one page, numbers only)
    'ra_pack',         # Research Agent: Research Pack and report card
    'ra_suggest',      # Research Agent: "RA suggested" people on Matching Candidates
    'sa_links',        # Screening Agent: which Naukri card and search string a CV came from
    'sa_check',        # Screening Agent: check list, SA's checks, CVs to open, results of CVs
    'sa_map',          # Screening Agent: function and product tags, Naukri Talent Map
    'sa_lessons',      # Screening Agent: lessons from results, approved by the admin
    'ma_points',       # Memory Agent: points, the admin's answers, approved changes and Undo
    'ma_missing',  # Memory Agent: missing data, report card of the agent
    'ma_client_report',  # Memory Agent: report card of a client, note before a call
    'ma_money',        # Memory Agent: invoices to make, payments, guarantee, terms of each client
    'ma_joining',      # Memory Agent: calls from the offer to the joining day, results and risks
    'ma_limits',       # Memory Agent: whom a client cannot hire from us
    'ma_today',        # Memory Agent: the short daily read for Claude
    'sa_report',       # Screening Agent: did a lesson help, report card of a position
    'sa_reasons',      # Screening Agent: people without a written reason, stage changes
    'sa_map_admin',    # Screening Agent: nearby list of the map, deleting a person, AI for unclear functions
    'mail_guard',      # per-job switch: automated e-mails OFF for that job's candidates
    'user_templates',  # per-recruiter email / WhatsApp templates
    'call_intel',      # saved call analyses (report + recording)
    'call_report',     # downloadable call report (Word + print-to-PDF; internal / client)
    'crm',
    'bd',
    'bd_records',
    'xp',
    'wa_agent',
    'freelancer',
    'scheduler',
    'orgmap',
    'notifications',
    'pitch',
    'final_result',    # Pitch tab: resume evidence + call evidence -> one final decision
    'storage_health',
    'backup_schedule', # Makes the daily backup every day, not only at a server start
    'todo',            # Tasks v2 — Any.do-style to-do engine on the reminders table
    'todo_ai',         # Tasks v2 Wave 5 — smart quick-add, daily plan, morning summary
    'matching',        # vector Job Matching (candidate) + Matching Candidates (mandate)
    'match_diag',      # read-only matching diagnosis for admins
    'naukri_screen',   # Chrome extension: screen a Naukri search page with DeepSeek
    'job_profile',     # Job Breakdown (core/important/nice) + extension profile explanation
    'screen_feedback', # Screener training: recruiter's ✓/✗ on search cards -> prompt examples, rule ideas, export
    'google_meet',     # Google Calendar + Meet invites for Video bookings
    'talent_map',      # Company Talent Map: a company's people side by side + client view (/talent-map)
    'job_link',        # job application link per mandate (social posts) -> straight onto that job's pipeline
    'cv_upload',       # Talent page: upload CV files -> candidate + stored CV (Central Database or a job)
    'assistant',       # HireLab Assistant side panel (paste / CV, never reads Naukri)
    'screen_page',     # Screen Naukri Page (#screen): the Assistant's Search-page screener as an ATS page
    'linkedin_capture',# HireLab Assistant: 1-click LinkedIn profile -> Central DB or BD workspace
    'meeting_tasks',   # scheduler meetings -> Tasks, and 10-minute task alerts
    'cand_agent',      # AI Agent tab on the candidate profile: instruction -> approved e-mail / WhatsApp draft / reminder
    'reengage',        # 6-monthly candidate re-engagement e-mails + dashboard (/reengage)
    'jobmail',         # Job-Match Mail: vector match + AI check + approve + send (/jobmail)
    'segments',        # Talent Pool: segmentation + CV freshness + update log (/talent-pool)
    'newsletter',      # Market Pulse newsletter to Talent Pool segments (/newsletter)
    'hotlist',         # Hot List: engagement score + who to call today (/hotlist, callers: /my-calls)
    'backup_download', # Full database + CV backup download for the platform admin (/backup)
    'features',        # Settings -> Features: install / uninstall per user, on / off per company
    'app_nav',         # the app menu (☰ Menu) on every separate page
    'job_pulse',       # Jobs page: status line, whose move, next event, ₹ value, focus, SPOC view, chase, digest
    'finance',         # Invoicing → Profit & Cash: real P&L, GST/TDS, cash forecast, collections, freelancer commission (/finance)
    'team_activity',   # Team Activity: time on app, stage moves by recruiter, actions, insights (/team-activity, admin)
    'payments_online', # Razorpay: pay online after the trial / each month -> agency opens again automatically
    'profile_groups',  # your own profile groups (Sales, Production …) with sub-fields, searchable in Talent
    'mail_sync',       # Gmail: guided connect, auto-sync of every mailbox, status + plain errors
    'mail_power',      # Email Box: delete reaches Gmail Trash, Gmail-style search, DeepSeek compose
    'mail_diag',       # Email Box: read-only sync diagnosis (ATS vs Gmail), Wave 1 step one
    'mail_cleanup',    # Clean up the old Gmail copy: shows the numbers first, deletes only on an admin's press
    'mail_mirror',     # Email Box: whole-mailbox Gmail -> ATS state (read, stars, archived, deleted, threads)
    'intro_tour',      # first sign-in: a guided walk through every tab
    'ai_meter',        # AI cost meter in ₹: per agency and per recruiter
    'perf',            # Speed: indexes on the core tables (candidates, stage_history, events …)
    'learning',        # Learning: Electrical Industry Explorer, edits saved per agency (/learning)
    'interview_coord', # Interview Coordination: availability slots -> chat card -> lock / cancel (candidate profile tab)
    'team_chat',       # Team Chat: channels, DMs, threads, @mentions, files, candidate/job cards (/team-chat)
    'chat_calls',      # Team Chat: audio / video calls + screen sharing (WebRTC, /call/<id>)
    'bd_calling',      # BD workspace -> Calling: cold-calling sheet, understanding, AI e-mails, follow-ups (/api/bd/calling)
    'insight_capture', # Insight Wave 1: reasons for every "no", client feedback, market notes, call capture, auto-tags, 6:30 check
    'insight_company', # Insight Wave 2: Company Intelligence tab on the Talent Map (/api/talent-map/intel)
    'insight_market',  # Insight Wave 3: Market Intel page + Talent Pulse draft (/market-intel)
    'academy',         # HireLab Academy: every feature explained + ask a question (/academy)
    'skill_engine',    # Skill Engine phase 1: skill dictionary + job skill spec + candidate skill depth
    'call_desk',       # Call Desk: owner / sourcer / caller per position, calls with deadlines, handover (/call-desk)
    'wa_desk',         # WhatsApp Desk: number per caller, inbox, templates, STOP (/wa-inbox); needs wa_agent + call_desk before it
    'one_person',      # One person = one profile + one CV: update known people, keep old CVs, "same person?"
    'memory',          # Memory: shared business notes for the team + Claude (/api/memory, context briefing)
]

_MIGRATIONS = []
_IMPORTED = False


def import_all_modules():
    """Import every module once so their @register_migration decorators fire.
    Separated from register_all so migrations can run before the Flask app is
    finalised. Safe to call multiple times."""
    global _IMPORTED
    if _IMPORTED:
        return
    for name in _MODULE_NAMES:
        try:
            import_module(f'modules.{name}')
        except Exception as e:
            print(f'[modules] failed to import {name}: {e}')
    _IMPORTED = True


def register_migration(fn):
    """Modules call this to have their schema built on startup."""
    _MIGRATIONS.append(fn)
    return fn


def run_migrations(conn):
    """Invoked from server.py init_db() after core tables are ready."""
    for fn in _MIGRATIONS:
        try:
            fn(conn)
        except Exception as e:  # never let one module's migration crash boot
            print(f'[modules] migration failed for {getattr(fn, "__name__", fn)}: {e}')


def register_all(app):
    """Import each module (if not already) and register its Blueprint."""
    import_all_modules()
    for name in _MODULE_NAMES:
        try:
            mod = import_module(f'modules.{name}')
            if hasattr(mod, 'bp'):
                app.register_blueprint(mod.bp)
                print(f'[modules] mounted: {name}')
            # A module may expose extra blueprints (e.g. public HTML pages served
            # at a non-/api path). Mount any Blueprint attribute besides `bp`.
            from flask import Blueprint as _BP
            for attr in dir(mod):
                obj = getattr(mod, attr)
                if attr != 'bp' and isinstance(obj, _BP):
                    try:
                        app.register_blueprint(obj)
                        print(f'[modules] mounted extra blueprint: {name}.{attr}')
                    except Exception as e:
                        print(f'[modules] failed extra bp {name}.{attr}: {e}')
        except Exception as e:
            print(f'[modules] failed to mount {name}: {e}')
