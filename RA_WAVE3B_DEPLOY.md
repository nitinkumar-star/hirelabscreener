# Research Agent, Wave 3B: client report

One page in English for each job: what was done, in numbers. For company admins only.

## How it works
- **RA tab, Client report, Prepare report:** choose the period, read the warnings, untick company names you do not want to show, open the client page, print it or save it as PDF. Nothing is sent to the client.
- **On the page:** period, people reviewed, shortlisted, submitted, searches run, companies and cities covered, main reasons people did not fit.
- **Never on the page:** search strings, rules, notes, budget, costs, names of people. The server builds the page from a fixed list of fields. A test fills the ATS with marked secrets and proves that none of them is in the report or on the page.
- **People reviewed:** each person counts once, with the latest answer. Records that are "possibly the same" count as one.
- **Shortlisted:** ever reached Interested or later on this job. **Submitted:** ever reached Shared with Client or later. After a move from another job, only what happened since the move counts.
- **Searches run:** left out if any screening in the period has no recorded string. The admin sees why.
- **Companies:** where the reviewed people work now. The client, its group and the avoid list are left out.
- **Reasons:** broad groups made by code from the saved scores. No AI call.
- **Period:** starts at the first recorded activity on the job, unless you choose dates.

## Files
- New: `modules/ra_report.py`, `test_ra_report.py`, this note
- Changed: `modules/__init__.py`, `ra-desk-ui.js`, `mcp_server.py`

## Database
No change.

## Deploy
Merge the pull request, wait for Render, reload the ATS with Ctrl+Shift+R.

## Check on screen (as company admin)
1. Open a job that was screened, **RA** tab, **Client report**, **Prepare report**.
2. Read the warnings. Old screenings have no string, so "searches" is missing for that period.
3. Compare "submitted" with the people you know you sent. Tell us if it differs.
4. Untick a company, open the client page, print it to PDF.
5. As a recruiter there is no RA tab, and the address of the page is refused.

## Connector tool (version 1.10.0, company admins only)
| Tool | Input | Output |
|---|---|---|
| `ra_client_report` | `mandate_id`; optional `date_from`, `date_to` | `report` (what the client may see), `for_admin` (`warnings`, `companies`) |

Example (made-up):
```json
{"tool": "ra_client_report", "arguments": {"mandate_id": 101, "date_from": "2026-12-01", "date_to": "2026-12-31"}}
```
For the skill: a missing number is not known, so say that and never estimate it. Never pass `for_admin` to a client.

## Roll back
Revert the merge commit on GitHub. Nothing was stored, so nothing is left behind.

## Not done, not tested
- Not tested with live data or the real Claude connector.
- A company name that was read wrongly from a Naukri card can appear in the list. Untick it.
- The report is calculated each time. Save the PDF if you need the numbers of a certain day.
