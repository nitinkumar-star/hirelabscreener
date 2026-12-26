# Research Agent, Wave 1: search history

Every Naukri search string becomes one permanent, numbered record. Screened pages are linked to it, and each string shows its results.

## How it works
1. A draft gets a number such as `LVS-007` (LV Sales, 7th string). A draft can be edited.
2. A company admin approves it. After that the text cannot change; the database itself refuses. A correction is a new string that points to the old one. Nothing can be deleted.
3. After running it on Naukri, press **Mark as searched** (with the total Naukri showed).
4. Pages pasted now, in the extension or on Screen Naukri Page, are linked to that string. The extension is unchanged.
5. If a newer string is approved but not marked as searched, the page is saved as "String not recorded". Pick the right string in the list.

The active string is the one approved or marked as searched last. "Searched again" on an older string makes that one active.

## New, seen before, possibly the same
- **Seen before:** same name, same current company, and an experience that fits (within one year). When a card has no experience, the same city.
- **Possibly the same:** only the name matches. Records are never merged on a name alone.
- **New:** not seen in any screening of the company. People seen only on another job are shown separately.
- Two cards of one person count once. Phone numbers and emails are never stored.

## Database (additions only)
New tables: `ra_families`, `ra_strings`, `ra_string_events`, `ra_people`, `ra_people_words`, `ra_sightings`, `ra_runs_done`.
New column: `ext_screen_runs.string_id`. Two new indexes and two triggers that protect approved strings.
Measured size: about 34 MB per 100,000 cards, on top of the cards themselves.

## Files
- New: `modules/ra_search.py`, `modules/ra_people.py`, `ra-ui.js`, `test_ra_search.py`, this note
- Changed: `modules/screen_runs.py`, `modules/naukri_screen.py`, `modules/screen_page.py`, `screen-page.js`, `modules/access.py`, `modules/tenant_guard.py`, `modules/__init__.py`, `mcp_server.py`, `index.html`

Also fixed: batches of one page that arrive together no longer become two or three analyses.

## Deploy
Merge the pull request. Old screenings are loaded in the background, starting about a minute after the start, without any AI call. While this runs the card says so.

## Check on screen (as company admin)
1. Open a job, **Job Breakdown**, and scroll to **Search history**. Old pages are listed as "String not recorded".
2. Press **New string**, save, **Approve**, then **Mark as searched**.
3. Screen a Naukri page for this job. The summary names the string and shows new and seen before.
4. Paste the same page again: everyone is "seen before".
5. Log in as a recruiter: the card is not there.

## Connector tools (version 1.7.0, company admins only)
Write tools follow the existing `MCP_ALLOW_WRITES` switch. `string_id` is the `id`, not the number.

| Tool | Input | Output |
|---|---|---|
| `ra_search_history` | `mandate_id`, `family`, `status`, `limit`, `offset` (all optional) | `strings` with results, `total`, `next_offset` |
| `ra_string_results` | `string_id` | `string`, `changes`, `analyses` |
| `ra_create_string` (write) | `mandate_id`, `family`, `text`; optional `filters`, `angle`, `reason`, `replaces_id` | the draft, with `number` and `repeat_of` |
| `ra_approve_string` (write) | `string_id`, `text`, `user_words`, `confirmed` | the string, now Approved |
| `ra_mark_searched` (write) | `string_id`, `total_results` | the string, now Searched |

Examples:
```json
{"name": "ra_search_history", "arguments": {"family": "LV Sales"}}
{"name": "ra_string_results", "arguments": {"string_id": 7}}
{"name": "ra_create_string", "arguments": {"mandate_id": 101, "family": "LV Sales", "text": "\"LV switchgear\" AND sales", "angle": "Products", "reason": "Titles are covered"}}
{"name": "ra_approve_string", "arguments": {"string_id": 7, "text": "\"LV switchgear\" AND sales", "user_words": "haan, chala do", "confirmed": true}}
{"name": "ra_mark_searched", "arguments": {"string_id": 7, "total_results": 412}}
```
`ra_approve_string` is refused when the text differs from the saved draft or the user's words are missing. The server cannot know who typed the yes, so the words, the name and the time are shown on screen.

The tools exist only on the connector the ATS serves itself (`/connector/mcp`). A separate `hirelab-mcp` service needs the new `mcp_server.py` copied to it.

## Roll back
Revert the pull request. The new tables stay unused and nothing is lost. Pages screened meanwhile are loaded after the next deploy, as "String not recorded".

## Not done or not tested
- The research note, coverage and the RA tab come in Wave 3.
- Not tested on live data or with the real extension.
- The Claude side of approval depends on Claude following the tool's description.
