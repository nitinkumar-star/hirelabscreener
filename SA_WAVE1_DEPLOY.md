# Screening Agent (SA), Wave 1: check list, checks, and where a CV came from

The screening AI marks every Naukri card. SA (in Claude) rechecks only the doubtful ones. The admin decides. The ATS makes no AI call for this, so it adds no AI cost there.

- **Check list:** code picks the cards to recheck and gives them to Claude in small pages. No CSV is needed. Cards outside the list are counted.
- **SA's checks:** agree, wrong Skip, wrong Open or not sure, with one reason. The AI's own verdict and score never change.
- **Wrong Skips:** become Open only after the admin's yes. The yes is also saved as the admin's own decision, so the screening AI learns from it. **Undo** gives back what was there before.
- **CVs to open first:** SA's list, best first, with a mark for people already in the ATS.
- **Source of a CV:** a new CV is linked to its Naukri card and search string. When only the name agrees, it says **Source not confirmed** and the admin chooses.
- **Results per search string:** CVs added, shared, shortlisted, selected, rejected with reasons.

Screen: a job, tab **RA**, card **Screening check**. Company admins only.

## How cards are picked
In this order: no verdict; at an avoid company or the client but not Skip; Skip but at a target company now; Open; high Maybe (60 and above); Skip that was nearly Maybe (38 to 44); 8 other Skips, the same ones each time.
The limits follow `card_facts.py`. The current employer is read again from the card with today's code. One person with two cards counts once, with the latest card.

## When a CV is linked by itself
The name is compatible, the company or an earlier employer agrees, the experience does not contradict it, exactly one person fits, and the CV came within 60 days after the screening. Everything else with the same name waits for the admin.
Only CVs added by the extension, by upload or by hand are compared. The comparing runs when the Screening check is opened, not while a CV is added.

## Files
- New: `modules/sa_links.py`, `modules/sa_check.py`, `sa-ui.js`, `test_sa_check.py`, this note
- Changed: `modules/one_person.py`, `modules/screen_page.py`, `modules/access.py`, `modules/tenant_guard.py`, `modules/__init__.py`, `ra-desk-ui.js`, `index.html`, `mcp_server.py`

The browser extension did not change.

## Database
Four new tables: `sa_links`, `sa_checks`, `sa_cv_list`, `sa_pages`. No table or column is dropped or renamed.

## Deploy
Merge the pull request, wait for Render, reload the ATS with Ctrl+Shift+R. In Claude, start a new chat so that the new tools load.

## Check on screen
1. Open a job that has a screening, tab **RA**, **Screening check**: counts of the latest screening are there.
2. Ask Claude to check that screening. The CV list and the wrong Skips appear after a reload.
3. Press **Yes, Open** on one wrong Skip, then **Undo**.
4. Add one CV from that screening, reload: the search string shows 1 CV added, or the CV waits under **Source not confirmed**.
5. Once: **Link candidates who were in the ATS before**, **Show the count**, then **Save these links**.

## Connector tools (version 1.13.0, company admins only; the four that save follow the write switch)
| Tool | Input | Output |
|---|---|---|
| `sa_check_list` | `analysis_id`, `offset` | `counts`, `missing_cards`, `cards` (up to 45), `left`, `next_offset` |
| `sa_save_checks` | `analysis_id`, `items` [`n`, `opinion`, `reason`] (up to 60) | `saved`, `waiting_for_the_admin` |
| `sa_record_yes` | `analysis_id`, `items` [`n`, `name`], `user_words`, `confirmed` | `saved`, `waiting_for_the_admin` |
| `sa_save_cv_list` | `analysis_id`, `items` [`n`, `reason`] (up to 30, best first) | `saved`, `list_no`, `already_in_ats` |
| `sa_cv_results` | `mandate_id`, `string_id`, `analysis_id`, `offset` | `by_string`, `source_not_confirmed`, `cvs` (up to 20), `next_offset` |
| `sa_save_cv_check` | `link_id`, `result` (good, wrong, unsure), `reason` | `result`, `reason` |

Examples (made-up):
```json
{"tool": "sa_check_list", "arguments": {"analysis_id": 501, "offset": 0}}
{"tool": "sa_save_checks", "arguments": {"analysis_id": 501, "items": [{"n": 12, "opinion": "wrong_skip", "reason": "Sells MCCB at a target company"}]}}
{"tool": "sa_record_yes", "arguments": {"analysis_id": 501, "items": [{"n": 12, "name": "Asha Rao"}], "user_words": "haan, Asha ko Open karo", "confirmed": true}}
{"tool": "sa_save_cv_list", "arguments": {"analysis_id": 501, "items": [{"n": 12, "reason": "Target company, right product"}]}}
{"tool": "sa_cv_results", "arguments": {"mandate_id": 101}}
{"tool": "sa_save_cv_check", "arguments": {"link_id": 77, "result": "good", "reason": "Card and CV both show LV panel sales"}}
```
Find `analysis_id` with `ats_read` on `/api/screen-runs` (`mandate_id`). Opinions: `agree`, `wrong_skip`, `wrong_open`, `unsure`.

For the `screening-agent` skill: replace the CSV download and the script with `sa_check_list`; replace the "Screening checks" note with `sa_save_checks`, `sa_save_cv_list` and `sa_save_cv_check`. For the `research-agent` skill: read `by_string` from `sa_cv_results` before the next string.

## Roll back
Revert the merge commit on GitHub. The new tables stay and are not used. Decisions already saved for the screening AI stay too; use **Undo** first if they should go.

## Not done, not tested
- Not tested with live data, the real Claude connector or a real Naukri page.
- The warning about missing cards works only for pages screened with **Screen Naukri Page** after this deploy. The extension does not report how many cards the page had, so there it says "not known".
- Function and product tags, the talent map and lessons are Waves 2 and 3.

## Corrected after the first live check
- Some cards showed the city "ai_text", a label of the Naukri page. The city is now read correctly, and people saved earlier are corrected once at the start.
- A card that shows only an earlier job no longer counts as "works at a target company now". It says "no current job shown", with the last job. The Screen Naukri Page also leaves the current company empty for such a card.
- **Screening score (changed later, after counting the effect):** an earlier job is no longer scored as the current one. A past target company gives 7 points instead of 12, a past avoid company no longer forces a Skip, and the AI is told that the card shows no current job. Such cards carry the flag "no current job shown". On 3,797 saved cards, 397 had no current job and 10 verdicts would differ. Saved verdicts do not change; only new screenings use it.
