# Screening Agent (SA), Wave 3A: lessons and missing reasons

## What is new
1. **Lessons** (RA tab of a job, and RA Desk). SA in Claude suggests; only a company admin approves, on the ATS screen.
2. **Prepared change.** After approval the admin sees what would change and where, and puts it there with a second click.
3. **Research Pack** shows RA the approved lessons, inside its 8,000-character limit.
4. **Missing reasons** (sidebar): rejected, unsuitable or not-interested people without a written reason, by job and by the person who moved them. Last 6 months; older ones behind a button.
5. **RA Desk** also shows lessons, wrong Skips, tag corrections and missing reasons that wait.

## What the server refuses
- Fewer than 3 different people. The same person twice in the ATS counts once.
- A rejected person without a written reason ("Other" needs a detail).
- Pay, notice period, position on hold, location, counter offer or personal reasons as proof against a company or title, also when the lesson is filed under another heading but names the person's company.
- People of another client in a client lesson. A family lesson needs people of at least 2 clients.
- People who do not work at the named company, do not have the named title, or are not linked to the named string.
- Names of the people in the proof, phone numbers, e-mails, and words about gender, religion, caste or family status.

The proof is checked again at approval. If a stage or reason changed, approval is refused and says why.

## Where an approved lesson goes
| Lesson about | For a job or client | For a family |
|---|---|---|
| Company, title | Draft of the job's research note | Coverage sheet |
| String | Draft of the job's research note | Draft of one job's research note |
| How cards are judged | Suggested rule of the job, in the rule book | Suggested family rule |
| SA's own checking | Nowhere: SA reads it | Same |

A note draft or suggested rule still needs its usual approval. A company on the Avoid list never leaves it through a lesson. Removing a lesson does not undo a change that was already made.

## Files
- New: `modules/sa_lessons.py`, `modules/sa_reasons.py`, `sa-lessons-ui.js`, `test_sa_lessons.py`, this note
- Changed: `modules/ra_pack.py` (lessons), `modules/ra_notes.py` and `modules/ra_rules.py` (saving moved into a shared function, same behaviour), `modules/access.py` (see below), `modules/tenant_guard.py`, `modules/__init__.py`, `ra-desk-ui.js`, `index.html`, `mcp_server.py` (1.15.0), `test_sa_check.py`

`server.py`, the extension, screening scores and Matching Candidates did not change.

**Access:** recruiters were blocked from every `/api/sa/` address. Now they can read exactly one, `/api/sa/missing-reasons`, and get only the jobs assigned to them. Everything else stays admin only. Freelancers have no access.

## Database
Four new tables: `sa_lessons`, `sa_lesson_proof`, `sa_lesson_log`, `sa_lesson_places`. Proof is stored as numbers of candidates and strings, without names. Nothing is dropped or renamed.

## Deploy
Merge the pull request, wait for Render, reload the ATS with Ctrl+Shift+R. Reconnect the Claude connector if the new tools do not show.

## Check on screen
1. Sidebar, **Missing reasons**: write one reason; the person leaves the list.
2. **RA Desk**: the card "Screening Agent: waiting for you".
3. Log in as a recruiter: Missing reasons shows only their jobs.
4. In Claude ask SA for lessons, then approve or refuse one on the RA Desk.

## Connector tools (for the skills)
| Tool | Input | Output |
|---|---|---|
| `sa_read_lessons` | `mandate_id`, `status`, `reader` (RA, Screening, SA), `offset`; all optional | Lessons with proof by candidate number. Without `status`: only Approved and Working |
| `sa_suggest_lesson` | `mandate_id`, `level` (position, client, family), `about` (company, title, string, cards, checks), `verdict` (good, bad), `names`, `seen`, `suggestion`, `candidate_ids`, `strings` | The lesson as Suggested, or the reason it was refused |
| `sa_stage_changes` | `since` (date), `mandate_id`, `offset` | Stage changes with the reason, and `read_at` for the next time |
| `sa_missing_reasons` | `mandate_id`, `older`, `offset`; all optional | People without a reason, counts by job and recruiter |

`ra_research_pack` now also returns `lessons`.

Examples:
```
sa_read_lessons      {"mandate_id": 12, "reader": "RA"}
sa_suggest_lesson    {"mandate_id": 12, "level": "client", "about": "company", "verdict": "bad", "names": ["Demo Panels"],
                      "seen": "3 of 4 people were rejected for technical depth", "suggestion": "Move Demo Panels to doubtful",
                      "candidate_ids": [101, 102, 103]}
sa_stage_changes     {"since": "2026-12-01", "mandate_id": 12}
sa_missing_reasons   {"mandate_id": 12}
```

**screening-agent skill:** use `sa_stage_changes` and `sa_missing_reasons` for Job C, `sa_suggest_lesson` instead of the "Lessons" Memory notes. Approval happens on the ATS screen, not in chat.
**research-agent skill:** follow `lessons` in the Research Pack. Never follow a Suggested lesson.

## Roll back
Revert the merge commit on GitHub. The new tables stay and are not used. Drafts and suggested rules that were already saved stay too.

## Not done, not tested
- Wave 3B: numbers before and after the next 2 strings, SA suggesting Working or Removed, report card per position.
- Old SA Memory notes are not copied: a search on 27 Dec 2026 for "Screening checks" and "Lessons" found none.
- Not tested with live data or the real Claude connector.
- A person counts on the job they are on now. Moved to another job after a rejection, they are no proof for the old one.
- One client written in two very different ways (a short form and the full name) counts as two clients.
