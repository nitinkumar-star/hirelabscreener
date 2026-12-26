# Research Agent, Wave 4A: Research Pack and report card

For company admins only. Both are counted by code from saved data: no AI call, no cost, nothing is stored.

## Research Pack
What the ATS already knows about this kind of position. RA reads it before it researches. At most 8,000 characters as the connector sends it.
- **Kind of position:** the function in the job title and the products in the title and Job Breakdown. A production manager or a cable salesperson is not counted for an LV switchgear sales job.
- **Companies and titles** of these people, with counts. People in the ATS and people on screened Naukri pages are counted separately. Spellings of a company are joined.
- **What became of people** from these companies: shortlisted (Interested or later), selected (Offered, Placed, Joined), rejected (by the client, or Not Suitable), over all jobs of the family.
- **Seen on Naukri, not on the job's company list.**
- **Best and weakest strings**, by the share of Open. Strings with fewer than 20 people are not judged.
- **Untried** items of the coverage sheet.
- **Missing** says what is not known. `left_out` says how many lines were cut to stay inside the limit.
- No names, phones or e-mails of people.

## Report card
For each job: new companies you confirmed, Open and new people per string, shortlisted, selected, your corrections.
"New company" means one that you took from a research note into the Job Breakdown.
Shortlisted and selected are exact for the job. Per string they are approximate, because the ATS compares name and company.

## Files
- New: `modules/ra_pack.py`, `test_ra_pack.py`, this note
- Changed: `modules/ra_report.py` (the stage reading is shared now, same numbers), `modules/__init__.py`, `ra-desk-ui.js`, `mcp_server.py`

## Database
No change.

## Deploy
Merge the pull request, wait for Render, reload the ATS with Ctrl+Shift+R.

## Check on screen (as company admin)
1. Open an LV Sales job, **RA** tab, **Research Pack**, **Show what RA reads**. Do the products and companies fit the job?
2. Read "What is missing". Without a family there is no coverage and only this job is counted.
3. **RA report card**, **Show**.

## Connector tool (version 1.11.0, company admins only)
| Tool | Input | Output |
|---|---|---|
| `ra_research_pack` | `mandate_id` | `job`, `people`, `companies`, `titles`, `outcomes`, `not_on_list`, `untried`, `best_strings`, `weakest_strings`, `missing`, `left_out` |

Example (made-up):
```json
{"tool": "ra_research_pack", "arguments": {"mandate_id": 101}}
```
A line in the answer: `"Demo Switchgear: 12 in ATS, 30 seen on Naukri, on the target list"`.
For the skill: read the pack first when a position starts or resumes. Do not open the company pages of the ATS. Say what is in `missing`; never guess it.

## Roll back
Revert the merge commit on GitHub. Nothing was stored, so nothing is left behind.

## Not done, not tested
- Not tested with live data or the real Claude connector.
- A person can be both in the ATS and on a Naukri page. The two counts are not added up.
- A person whose title and profile do not show a function is not counted.
- "RA suggested" on Matching Candidates comes in Wave 4B.
