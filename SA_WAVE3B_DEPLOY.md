# Screening Agent (SA), Wave 3B: did a lesson help, and the report card

## What is new
1. **Did it help?** (button on every lesson in use): strings, people, Open, CVs added, shortlisted, rejected and wrong Skips, before and after the approval.
2. **SA suggests Working or Removed.** Only after 2 new strings were screened and with at least 20 people before and after. The admin answers on the RA Desk: **It is working**, **Remove** or **Keep it as it is**.
3. **SA report card** (RA tab of a job): wrong Skips per 100 checked cards, suggested CVs that were a good choice, how many were shortlisted, lessons working or removed.

Under 20 people, cards or CVs no percentage is shown, only "not enough data" and the plain counts.

## How it is counted
- **After**, for a lesson RA reads: strings written after the approval. For a lesson about judging cards or SA's checks: strings first screened after it. All other screened strings are **before**.
- Only strings of the jobs the lesson applies to. Screenings without a recorded string do not count.
- The date is the approval of the lesson. If its rule or note draft was approved later, some "after" strings did not use it yet.
- A wrong Skip counts unless the admin refused it. A person on two versions of a CV list counts once.
- The numbers show what happened, not why.

## Files
- New: `modules/sa_report.py`, `test_sa_report.py`, this note
- Changed: `modules/sa_lessons.py`, `modules/__init__.py`, `sa-lessons-ui.js`, `ra-desk-ui.js` (one line), `mcp_server.py` (1.16.0), `test_sa_check.py`

`server.py`, access rules, the extension, screening scores and Matching Candidates did not change.

## Database
Three new columns in `sa_lessons`: `advice`, `advice_why`, `advice_at`. Nothing is dropped or renamed.

## Deploy
Merge the pull request, wait for Render, reload the ATS with Ctrl+Shift+R. Reconnect the Claude connector if the new tools do not show.

## Check on screen
1. Open a job, **RA** tab, **SA report card**, **Show**.
2. On an approved lesson press **Did it help?**. Soon after the approval it must say "Not enough data yet" and what is missing.

## Connector tools (for the skills)
| Tool | Input | Output |
|---|---|---|
| `sa_report_card` | `mandate_id` | Checks, CVs, lessons, and `effects`: before and after for up to 5 lessons in use |
| `sa_suggest_lesson_status` | `lesson_id`, `status` (Working, Removed), `reason` | The suggestion, or what data is still missing. The status itself does not change |

Examples:
```
sa_report_card             {"mandate_id": 12}
sa_suggest_lesson_status   {"lesson_id": 4, "status": "Working", "reason": "Open rose from 20% to 47%"}
```

**screening-agent skill:** take the report card from `sa_report_card`; say "not enough data" where it does. After 2 new strings use `sa_suggest_lesson_status`.
**research-agent skill:** no change.

## Roll back
Revert the merge commit on GitHub. The new columns stay and are not used.

## Not done, not tested
- Old SA Memory notes are not copied: a search on 27 Dec 2026 found none.
- Not tested with live data or the real Claude connector.
