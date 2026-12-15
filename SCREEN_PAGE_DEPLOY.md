# Screen Naukri Page (#screen) — Deploy Guide (Dec 2026)

The HireLab Assistant's **Search page** screener ("Screen these profiles") as a normal ATS page,
so it also works where the Chrome extension's side panel cannot be opened (Claude in Chrome
cannot open `chrome-extension://` pages).

Sidebar → **Screen Naukri Page** (or `https://<your-ats>/#screen`): pick a mandate, paste a whole
Naukri Resdex search-results page (Ctrl+A, Ctrl+C), press **Screen**. Rows appear as each batch
of 12 finishes.

## Same logic as the extension
The extension already did its screening on the server, in two calls:
`POST /api/assistant/split` (page → cards) and `POST /api/extension/screen` (≤ 12 cards → verdicts).
Their route bodies are now two shared functions, and the new page runs the same two:

| Function | Used by |
|---|---|
| `modules/assistant.py: split_page(core, text)` | `/api/assistant/split` and the new page |
| `modules/naukri_screen.py: screen_cards(conn, core, m, profiles)` | `/api/extension/screen` and the new page |

Both routes answer exactly as before (same JSON, same errors). A test checks that the page and
the extension routes give the same verdict and score for every card. The extension is not changed.

What screening uses (unchanged): the Job Breakdown (target / acceptable / avoid companies,
NOT-THIS items, locations), the recruiter's rules for the mandate, their past ✓/✗ decisions,
the CTC budget and experience range, experience / CTC / notice read in code, one score formula,
and the duplicate check. AI calls go through `call_deepseek()`, so DeepSeek or Gemini, as set
in Settings.

## API
`POST /api/screen-page` `{mandate_id, page_text}` → **202** `{ok, job_id, status: "running", poll_url}`
- 400: text empty or shorter than 80 characters; missing / non-numeric `mandate_id`;
  no AI key (`kind: "nokey"`)
- 401 not logged in · 403 freelancer, or recruiter not on the mandate · 404 mandate of another
  agency or unknown · 429 two screenings already running for this user

`GET /api/screen-page/<job_id>` → `{status: running|done|error, stage: splitting|screening|done|error,
done, total, expected, counts {SHORTLIST, MAYBE, SKIP, UNKNOWN, in_ats}, warnings, error, rows, elapsed}`.
Only the user who started the job can read it (404 for anyone else). Jobs are kept in memory for
30 minutes after they finish.

Each row: `n, key, name, verdict (SHORTLIST|MAYBE|SKIP|UNKNOWN), verdict_raw (open|maybe|skip|unknown),
score, reason, flags, experience, ctc, expected_ctc, notice, location, current_title, current_company,
company_class, previous, education, preferred_locations, key_skills, headline,
ats {exists, label, matches [{candidate_id, mandate_id, job, client, stage, where, level, date}]}`.
Fields the card does not show are blank. `exists` is true for a strong match (name + company or
Naukri ref); a same-name-only match in this job is listed with `exists: false` ("Maybe").

Why a job: a full page (60–100 cards) takes 1–3 minutes, close to gunicorn's `--timeout 180`.
The job runs in a thread in the same process, so it needs **one gunicorn worker** (as in
`Procfile` / `render.yaml` today). With more workers a poll may reach a worker that does not
have the job (404).

## Page ids (for automation)
`#screen-mandate` (dropdown, active mandates) · `#screen-input` (textarea) · `#screen-run` (button) ·
`#screen-status` (text exactly `running`, `done`, or the error text; `data-state` = idle|running|done|error) ·
`#screen-results` (table; each body row has `data-verdict` and `data-name`) ·
`#screen-progress`, `#screen-summary`, `#screen-warnings` (plain text). No alert / confirm dialogs.

## Files
| File | Status |
|---|---|
| `modules/screen_page.py` | NEW — routes, background job, card field reader, "already in ATS" with date, serves `/screen-page.js` |
| `screen-page.js` | NEW — the page (repo root, like `memory-ui.js`) |
| `test_screen_page.py` | NEW — 16 tests |
| `SCREEN_PAGE_DEPLOY.md` | NEW — this file |
| `modules/naukri_screen.py` | changed — `/api/extension/screen` body moved into `screen_cards()`; `ScreenError`, `ai_error_info()`, `clean_profiles()` added |
| `modules/assistant.py` | changed — `/api/assistant/split` body moved into `split_page()` |
| `modules/__init__.py` | changed — one line: registers `screen_page` |
| `index.html` | changed — script tag, `#screen-view` container, sidebar link, `#screen` in the hash routing (12 lines) |

Database: **no change** — no new table, no new column.

## Checks done
- `python -m py_compile` on every changed Python file; `node --check screen-page.js`;
  `node --check` on every inline script of `index.html` (one block that is an HTML comment mentioning
  a script tag is skipped by the checker, same as on `main`).
- Every test file run on its own: all pass (`test_mcp_*` skip: `mcp` package not installed).
- Real browser (Playwright) against a local server with a fake AI: sidebar link, `#screen` deep link,
  dropdown, status texts, rows with `data-verdict` / `data-name`, leaving to Tasks and Back.
- Not run against the real AI or a real Naukri page here.

## Rollback
**Via GitHub:** on the merged pull request press **Revert** and merge the revert PR; Render redeploys.

**Via files:** restore these from the `rollback/` folder of the zip (they are the versions from before this change):
`index.html`, `modules/__init__.py`, `modules/assistant.py`, `modules/naukri_screen.py`.
Then delete `modules/screen_page.py`, `screen-page.js`, `test_screen_page.py`, `SCREEN_PAGE_DEPLOY.md`.
Restoring `modules/__init__.py` alone also switches the page's API off (the module is no longer loaded).
Nothing in the database needs undoing.
