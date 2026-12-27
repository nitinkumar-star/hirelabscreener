# Memory Agent, Wave 2A: calls from the offer to the joining day

OFF after the deploy. A company admin starts it on the MA Desk, tab **Joining**.

## Files

- New: `modules/ma_joining.py`, `test_ma_joining.py`
- Changed: `ma-desk-ui.js` (tab Joining, and the page of the team member), `index.html` (menu entry "Joining calls"; MA Desk is hidden for team members again),
  `modules/ma_points.py` (a move to Joined, a question that may be asked again for another date), `modules/ma_today.py` (joinings in the daily read),
  `modules/access.py` (a joining call in Tasks is seen only by its caller), `modules/tenant_guard.py`, `modules/__init__.py`,
  `server.py` (one call in the reminder loop), `mcp_server.py` (1.19.0)
- New tables: `ma_joining_settings`, `ma_joinings`, `ma_joining_calls`. No old table or column is changed.

## Deploy

1. Merge the pull request. Render deploys by itself.
2. In Claude, disconnect and connect the HireLab connector again, so that the two new tools appear.

## Check on screen

1. **MA Desk, Joining** says "Joining calls are OFF" and lists the people who would get calls, with the dates.
2. Choose who makes the calls and press **Start the calls**.
3. The calls are in **Tasks** too, as "Joining call: name".
4. **Save a call result** on one person. A risk shows next to the name.
5. **Change dates or caller**: move the joining date. Calls that were made stay, the coming ones change.
6. If a team member makes the calls: they see **Joining calls** in their menu, with only their own calls.

## How it behaves

- **Who:** stage Placed (it means "offer accepted"), or an own stage with "offer" in the name. Offers from before Start only when the joining date is still to come.
- **When:** every 14 days from the offer, 7 and 3 days before, and on the joining day. No 14-day call in the last 7 days.
  Offer 1 January, joining 2 March 2027: 15 January, 29 January, 12 February, 23 February, 27 February, 2 March.
- **No joining date:** the admin is asked once under Waiting; until then only the next 14-day call is planned.
- **No answer:** one more call the next day. After two in a row: the risk "No answer twice", then the normal plan goes on.
- **Late calls:** one saved result closes the older late calls as missed.
- **A task marked done without a result** shows "result missing".
- **Risks:** resignation not given, date moved, the person says the date is not right, counter or other offer, no answer twice.
- **A new date:** the admin on the screen changes it at once. From a team member or from Claude it waits for a yes.
- **Joining day:** a point asks "Did they join?". Only a yes moves the person to Joined. After a no it asks again when there is a new date.
- **Out of the process or Joined:** open calls and their tasks are removed, results stay. A new offer starts a new count.
- **The plan** follows the ATS within about a minute. If it fails, stage changes work as before.

## New connector tools

| Tool | Input | Output |
|---|---|---|
| `ma_read_joining_calls` | `view` (today, risks, all), `offset` | `on`, `people` with dates, `next_call`, `calls`, `risks`, `need`; no phone numbers |
| `ma_save_call_result` | `call_id`, `name`, `outcome` (spoke, no_answer), `user_words`; optional `resigned`, `date_ok`, `new_date`, `other_offer`, `note` | `saved`, `risks`, `next_call`; with a new date also the `point` that waits |

```json
{"tool": "ma_read_joining_calls", "view": "today"}
{"tool": "ma_save_call_result", "call_id": 12, "name": "Asha Verma", "outcome": "spoke", "resigned": "yes", "date_ok": "no", "new_date": "2027-03-16",
 "other_offer": "none", "user_words": "Spoke to Asha, resigned, joining is now 16 March, no other offer"}
```

`ma_read_today` now has `joining_calls` (on or off) and `joinings` (calls due, risks, missing dates).

## Roll back

Quick: **Switch off** on the same tab; planned calls and their tasks go, results stay. Full: revert the pull request. The three new tables stay and disturb nothing.

## Not done or not tested

- Money, invoices, guarantee and the calls after joining: Wave 2B.
- Calls are planned on Sundays and holidays too.
- Not tested: the live connector, real candidates, phone notifications.
