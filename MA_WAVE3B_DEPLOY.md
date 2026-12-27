# Memory Agent, Wave 3B: missing data and the agent's report card

Read-only. No new table, no AI, nothing to switch on.

## Files

- New: `modules/ma_missing.py`, `test_ma_missing.py`
- Changed: `ma-desk-ui.js` (tabs Missing data and MA report), `modules/ma_today.py` (weekly line about missing reasons), `modules/__init__.py`, `mcp_server.py` (1.22.0), `test_ma_points.py`

## Deploy

1. Merge the pull request. Render deploys by itself.
2. In Claude, disconnect and connect the HireLab connector again, so that the new tool appears.

## Check on screen

1. **MA Desk, Missing data:** four lists with their counts. "Open profile" and "Open job" open in a new browser tab.
2. "No reason written" shows the same number as the page Missing reasons.
3. **MA Desk, MA report:** choose a month. Before the first daily check it shows 0.

## What is counted

- **No joining date:** offer accepted (Offer or Placed stages), not joined, no joining date on the profile.
- **No client contact:** active jobs without a contact, or with a contact that was removed from the CRM.
- **No interview result:** the interview time is over, it was not cancelled or missed, and there is no result. The same list as in the daily read.
- **No reason written:** rejected, not suitable or not interested in the last 6 months, without a written reason. The list of `sa_missing_reasons`.
- **MA report:** points raised in the month with the answer they have now. An undone change counts as a yes and as undone. The percentage needs 5 answers.
- **Weekly check:** the first daily read on or after Saturday has `missing_reasons_this_week`. No daily read in a week means no reminder until the next one.

## New connector tool

| Tool | Input | Output |
|---|---|---|
| `ma_read_missing_data` | `view` (joining, contacts, interviews, reasons) and `offset`, both optional | without `view`: `counts` and the first 5 of each list; with `view`: `rows`, 25 per page |

```json
{"tool": "ma_read_missing_data", "view": "joining"}
```

The report card of the agent has no tool of its own: `ats_read /api/ma/report-card` with `month=2026-12`.

## Roll back

Revert the pull request. No data is left behind.

## Not done or not tested

- Nothing is filled in from these lists. The date, contact, result or reason is written on the page that opens.
- Not tested: the live connector and real data.
