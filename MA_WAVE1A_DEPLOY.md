# Memory Agent, Wave 1A: the daily list

MA (in Claude Duet) compares client e-mails with the ATS and adds points. The admin answers yes, no or later.
Only a yes changes the ATS. The ATS makes no AI call and reads no e-mail for this.

## Files

- New: `modules/ma_points.py` (points, answers, changes, Undo), `modules/ma_today.py` (daily read), `ma-desk-ui.js` (screen), `test_ma_points.py`
- Changed: `server.py` (the stage move, interview and interview result code is now in three functions, which the old screens and MA both use; behaviour is the same),
  `index.html` (menu entry and page), `mcp_server.py` (1.17.0), `modules/__init__.py`, `modules/access.py`, `modules/tenant_guard.py`
- New tables: `ma_points`, `ma_point_log`, `ma_runs`. No old table or column is changed.

## Deploy

1. Merge the pull request. Render deploys by itself; the tables are made at start.
2. In Claude, disconnect and connect the HireLab connector again, so that the four `ma_` tools appear.

## Check on screen

1. The menu shows **MA Desk** for a company admin, and not for a recruiter or freelancer.
2. It opens with "Nothing waits for you."
3. In Claude: "read the MA day". It answers with jobs, interviews and people with the client.
4. Ask Claude to add one point for a test candidate. The stage must stay the same until you press Yes.
5. Press Yes, open **What was changed**, press Undo. The stage is back, and the history shows both lines.

## How it behaves

- One question is asked once. A No opens again only with an e-mail (or your own words) of a later date.
- If somebody changed the value after MA asked, nothing is written and both values are shown.
- A warning is shown when the stage goes backwards, or the person is at Offer, Placed or Joined, or was rejected.
- Adding an interview moves the stage to Interview Inprocess, as on the normal screen. The point says so.
- The stage date is the day of your yes. The real date is in the note, and the daily read counts the waiting days from it.
- If the person is not certain, the point asks which record is meant.
- Undo works for 7 days, on the ATS screen only, and only if nothing changed since. An undone interview is shown as cancelled.
  An undone rejection also removes its saved reason; the old feedback line on the candidate stays, with a line that it was undone.
- The daily read moves its start time only when Claude ends the run with `run_as_of`. A broken run loses no e-mail.
- Kept from an e-mail: message id, date, sender's company, and a quote of at most 200 characters without phone, e-mail address or salary.
- When a person is deleted, the words about them are removed from MA at the next saved run.

## New connector tools

| Tool | Input | Output |
|---|---|---|
| `ma_read_today` | nothing | `as_of`, `read_from`, `waiting`, `approved_to_do`, `interviews_today`, `interviews_without_result`, `with_client`, `jobs`, `total`, `left_out` |
| `ma_add_points` | `points` (at most 20), `run_as_of` | a result for each point: saved with its number, or why not; `choose_from` when the person is not certain |
| `ma_record_answers` | `items` (at most 10), `user_words`, `confirmed` | a result for each point: changed, not changed (with `was`/`now` or `warnings`), closed, refused |
| `ma_past_points` | `view` (closed, changed, todo, waiting), `q`, `offset` | past points with proof, answer and old value, 25 per page |

Examples:

```json
{"tool": "ma_read_today"}
{"tool": "ma_add_points", "run_as_of": "2026-12-27T10:00:05", "points": [{"type": "stage", "change": "stage", "new_value": "Shared with Client",
  "name": "Asha Verma", "email": "asha@example.com", "mandate_id": 12, "text": "The CV went to the client on 15 Dec. Move to Shared with Client?",
  "proof": {"source": "email", "date": "2026-12-15", "message_id": "<m1@example.com>", "from_company": "Demo Client", "quote": "We have received the CV."}}]}
{"tool": "ma_record_answers", "items": [{"number": "MA-1", "name": "Asha Verma", "new_value": "Shared with Client", "answer": "yes"}], "user_words": "1 yes", "confirmed": true}
{"tool": "ma_past_points", "view": "changed", "q": "Asha"}
```

`move_candidate_stage` now says: for a change MA found, use `ma_record_answers`.

## Roll back

Revert the pull request on GitHub. The three new tables stay and disturb nothing. Changes already approved stay in the ATS.

## Not in this wave, not tested

- Client limits: Wave 1B. Offers, joinings and money in the daily read: Wave 2.
- Not tested with the live connector or with real e-mails.
- The server cannot check that the user really said yes. It checks the number, the name, the new value and the words, and keeps the words.
