# Research Agent, Wave 3A: RA tab, RA Desk, research notes, coverage

For company admins only. The server refuses recruiters, freelancers and other companies. The client report comes in Wave 3B.

## How it works
- **RA tab of a job:** next action, research note, search history, screening rules, coverage. Search history and Screening rules moved here from Job Breakdown.
- **RA Desk (sidebar):** notes, strings and rules that wait for approval (Approve / Reject), all active positions, families with their rules and coverage.
- **Research note:** every save is a new version; a saved version cannot be changed or deleted. Claude saves drafts only. A note is approved on the ATS screen; there is no connector tool for it.
- **Companies to the Job Breakdown:** only from an approved note. Every difference is shown first. New companies are ticked; moves and removals are not. Only ticked lines change. The old lists are kept in `ra_breakdown_changes`.
- **Coverage:** an item is "tried" only if a string that was marked as searched contains it (not behind NOT) or is linked to it. A title also counts when the string has a shorter phrase that finds it, such as "sales manager" for "Area Sales Manager". Cities are read from the filters too. Past employers and wide searches are linked by hand. An approved note adds its target and acceptable companies and its titles, if the job has a family.
- **Rejected string:** new status. It keeps its number and stays in the history.
- **Old notes in Memory** with the tag `ra`: RA Desk shows them and copies the ticked ones as the next action of their job. The originals stay.

## Files
- New: `modules/ra_notes.py`, `modules/ra_coverage.py`, `modules/ra_desk.py`, `ra-desk-ui.js`, `test_ra_desk.py`, this note
- Changed: `modules/ra_search.py`, `modules/ra_rules.py` (one text), `modules/tenant_guard.py`, `modules/__init__.py`, `mcp_server.py`, `index.html`, `ra-ui.js`, `ra-rules-ui.js`, `screen-page.js` (one text)

## Database (additions only)
New tables `ra_notes`, `ra_breakdown_changes`, `ra_next_actions`, `ra_coverage`, `ra_coverage_links`; two triggers that protect saved notes.

## Deploy
Merge the pull request, wait for Render, reload the ATS with Ctrl+Shift+R. Reconnect the Claude connector if the new tools are missing.

## Check on screen (as company admin)
1. Sidebar, **RA Desk**: the positions are listed. **Show what will be copied**, then **Copy the ticked notes**.
2. Open a job, **RA** tab: the copied text is under Next action, and the old search history and rules are there.
3. Write a small research note, save, approve.
4. **Send companies to Job Breakdown**: check the differences, then Cancel or change.
5. Coverage: add a city. It is "Not tried".
6. Log in as a recruiter: no RA tab and no RA Desk.

## Connector tools (version 1.9.0, company admins only)
| Tool | Input | Output |
|---|---|---|
| `ra_read_note` | `mandate_id` | `approved`, `draft`, last `versions`, `next_action` |
| `ra_save_note` (write) | `mandate_id`, `note`, `based_on` | the draft, and `kept_from_before` |
| `ra_set_next_action` (write) | `mandate_id`, `text` | the saved text |
| `ra_read_coverage` | `mandate_id` or `family`; `kind`, `not_tried_only`, `limit`, `offset` | `summary`, `items` with `tried` and `strings` |
| `ra_update_coverage` (write) | `mandate_id` or `family`; `items` | `added`, `already_there`, `linked`, `refused` with the reason |

Examples (made-up):
```json
{"tool": "ra_read_note", "arguments": {"mandate_id": 101}}
{"tool": "ra_save_note", "arguments": {"mandate_id": 101, "based_on": 1, "note": {"understanding": "Sells LV switchgear to panel builders", "companies": {"target": [{"name": "Demo Switchgear", "proof": "Makes MCCB, own website"}], "acceptable": [], "avoid": [], "doubtful": []}, "titles": ["Area Sales Manager"]}}}
{"tool": "ra_set_next_action", "arguments": {"mandate_id": 101, "text": "LVS-003 waits for approval"}}
{"tool": "ra_read_coverage", "arguments": {"mandate_id": 101, "not_tried_only": true}}
{"tool": "ra_update_coverage", "arguments": {"family": "LV Sales", "items": [{"kind": "wide", "name": "Product words without companies", "string": "LVS-003"}]}}
```
For the skill: read the note and the coverage first; send complete lists, because a field you send replaces the old field; use the number of the version you read as `based_on`.

## Roll back
Revert the merge commit on GitHub. The new tables stay and are not used. Search history and Screening rules return to Job Breakdown. A Job Breakdown that was changed keeps its new companies; the old lists are in `ra_breakdown_changes`. A rejected string would show a "Mark as searched" button in the old version; do not use it.

## Not done, not tested
- Not tested with live data, the real Claude connector or the real extension.
- The client report and its connector tool are Wave 3B.
