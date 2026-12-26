# Research Agent, Wave 2: rule book

The screening AI reads the active rules by itself, in the extension and on Screen Naukri Page. Nothing has to be pasted.

## How it works
- **Three levels:** this job, the family (such as LV Sales), all positions. If rules disagree, the job's rule wins, then the family's, then the one for all positions. The AI is told this order.
- **Family rules** are used after a company admin confirms the family of the job. The ATS proposes it from the search string.
- **Every change is kept:** old wording, person, date. Rules are switched off, not deleted. Any old wording can be restored.
- **Suggestions** from Claude are not used until a company admin presses Approve in the ATS. There is no connector tool to approve a rule. If the old rule was changed meanwhile, the suggestion cannot be approved.
- **The extension** is unchanged. Its list is the "this job" level, in both directions.
- **Limits:** 25 rules for a job, 20 for a family, 15 for all positions; 240 characters each. At the limit the change is refused with a message. Before this, extra rules and long text were cut without a word.
- **Conflict check:** after a rule is added, reworded, restored, switched on or approved on this screen, one small AI call looks for contradictions among the rules of that job. The rule is saved first, so a failed check loses nothing. It can miss a conflict.
- **Each saved screening** keeps the exact rules and versions that were used.
- With no family or all-position rules the AI gets exactly the same rule text as before.

The **AI check** button in Matching Candidates reads the same rules. The list order does not change, but old AI check results of a job are dropped when its rules change.

## Files
- New: `modules/ra_rules.py`, `ra-rules-ui.js`, `test_ra_rules.py`, this note
- Changed: `modules/naukri_screen.py`, `modules/screen_runs.py`, `modules/matching.py`, `modules/job_profile.py`, `modules/screen_feedback.py`, `modules/ra_search.py`, `modules/tenant_guard.py`, `modules/__init__.py`, `ra-ui.js`, `mcp_server.py`, `index.html`

## Database (additions only)
New tables `ra_rules`, `ra_rule_versions`, `ra_job_family`, `ra_rule_checks`; new column `ext_screen_runs.rules_book`; one trigger that refuses to delete old versions. `ext_screen_rules` keeps its place and format.

## Deploy
Merge the pull request. Existing rules appear in the new card when a job is opened.

## Check on screen (as company admin)
1. Open a job, **Job Breakdown**, **Screening rules**. The rules from the extension are listed under "This job".
2. Confirm the family on two LV Sales jobs. Add one family rule. It shows on both.
3. Screen a page, then open its analysis: the family rule is in the instructions.
4. Switch the rule off and screen again: it is gone.
5. Change a rule in the extension: it shows here, with History.
6. As a recruiter the card is not there, and the extension shows only the job's own rules.

## Connector tools (version 1.8.0, company admins only)
| Tool | Input | Output |
|---|---|---|
| `ra_active_rules` | `mandate_id` | `rules` by level (`id`, `text`, `status`), `suggestions`, `active`, `limits`, `conflicts`, `family` |
| `ra_suggest_rule` (write) | `text`, `reason`; for a new rule `level` + `mandate_id`; to reword one `replaces_id` | the suggestion, status `suggested` |

```json
{"name": "ra_active_rules", "arguments": {"mandate_id": 101}}
{"name": "ra_suggest_rule", "arguments": {"level": "family", "mandate_id": 101, "text": "Skip people who only sell cables", "reason": "5 of 6 were rejected"}}
{"name": "ra_suggest_rule", "arguments": {"replaces_id": 12, "text": "Minimum 5 years in LV", "reason": "Too few people at 6 years"}}
```
`ra_active_rules` lists switched-off rules too; the AI reads only those with status `active`.

## Roll back
Revert the pull request. The job's own rules keep working as before. Family and all-position rules stay stored but are not read.

## Not done or not tested
- Not tested with the real AI, on live data or with the real extension.
- A recruiter can see a company rule quoted in the reason of a card that breaks it.
- A family rule is checked for conflicts only against the job on whose screen it is changed.
- The candidate fit explanation still reads only the job's own rules.
