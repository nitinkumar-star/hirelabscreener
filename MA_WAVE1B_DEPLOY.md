# Memory Agent, Wave 1B: client limits

Whom a client cannot hire from us. Code checks it, not the AI. It is OFF after the deploy.

## Files

- New: `modules/ma_limits.py`, `test_ma_limits.py`
- Changed: `ma-desk-ui.js` (tab Client limits), `modules/ma_points.py` (a limit is a point that waits for a yes, with Undo),
  `modules/naukri_screen.py`, `modules/card_facts.py`, `modules/match_rank.py`, `modules/matching.py` (the check),
  `modules/ra_suggest.py`, `modules/sa_check.py`, `modules/ra_pack.py`, `modules/ra_rules.py`, `ra-rules-ui.js`, `modules/job_profile.py`, `index.html` (warnings and lists),
  `mcp_server.py` (1.18.0), `modules/__init__.py`, `modules/tenant_guard.py`
- New tables: `ma_client_limits`, `ma_limit_switch`. No old table or column is changed.

## Deploy

1. Merge the pull request. Render deploys by itself.
2. In Claude, disconnect and connect the HireLab connector again, so that the two new tools appear.

## Check on screen

1. **MA Desk, Client limits** says "The check is OFF".
2. Add a limit, for example a company with "people who work at this company now".
3. Press **Show the effect**. Works there now: Skip. Worked there earlier: no change.
4. Press **Switch on**.
5. Open a job of this client, **Job Breakdown**: a target company that breaks a limit has a yellow "Client limit" line. The breakdown itself is not changed.
6. Remove an old screening rule that says the same in words, if there is one. The AI can apply such a rule to former employees too.

## How it behaves

- **Current employees only:** present employees are a Skip in screening and out of range in Matching Candidates, with the reason. Former employees are not touched.
- **Current and former:** on a Naukri card also an earlier job that the card shows. In Matching the earlier jobs are read only where the profile text marks them as previous.
  Else the person gets the flag "check client limit".
- **No current employer on the card:** nobody is blocked. If the company is named, the flag "check client limit" is shown.
- **A brand among the skills** is not an employer.
- **Another name of the client:** its present employees are left out, and a job written under that name uses the same limits.
- The client's own present employees were left out before this wave already. That needs no limit.
- **A limit in words** is shown in the Research Pack and the rule book, but not checked by code. Gender, religion, caste, age and family are refused.
- After it is on, a newly approved limit counts at once. Old screenings do not change.
- RA cannot suggest a person who breaks a limit.
- While it is off, screening and matching give the same results as before. If it fails, they work without it.

## New connector tools

| Tool | Input | Output |
|---|---|---|
| `ma_read_client_limits` | `client` (empty: all) | `on`, `clients`, `limits` with text, proof, who approved |
| `ma_suggest_client_limit` | `client`, `value`, `proof`, `kind` (company, name, text), `scope` (current, current_and_former), `text` | the point number that waits, or why it was not saved |

Examples:

```json
{"tool": "ma_read_client_limits", "client": "Demo Client"}
{"tool": "ma_suggest_client_limit", "client": "Demo Client", "value": "Northwind Electric", "scope": "current", "text": "The client does not take present Northwind people. Save it?",
 "proof": {"source": "email", "date": "2026-12-15", "message_id": "<m1@example.com>", "from_company": "Demo Client", "quote": "Please do not send present Northwind employees."}}
```

The yes is recorded with `ma_record_answers`: `name` is the client, `new_value` is the new value of the point.
`ra_research_pack` and `ra_active_rules` now also return `client_limits`.

## Roll back

Quick: **Switch off** on the same screen. Full: revert the pull request. The two new tables stay and disturb nothing.

## Not tested

- The live connector, and real Naukri cards. The effect was tested on made-up cards.
