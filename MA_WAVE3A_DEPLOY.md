# Memory Agent, Wave 3A: client report card and note before a call

Read-only. No new table, no AI, nothing to switch on.

## Files

- New: `modules/ma_client_report.py`, `test_ma_client_report.py`
- Changed: `ma-desk-ui.js` (tab Clients), `modules/ma_today.py` (the first read of a month names the reports), `modules/__init__.py`, `mcp_server.py` (1.21.0), `test_ma_points.py`

## Deploy

1. Merge the pull request. Render deploys by itself.
2. In Claude, disconnect and connect the HireLab connector again, so that the two new tools appear.

## Check on screen

1. **MA Desk, Clients:** choose a client and a month, press **Report card**.
2. Compare "CVs shared" with the Client report of the client's jobs for the same days, and "Billed" with Finance for the same month.
3. Press **Note before a call**.
4. If one client has two names, save the second one under **Client limits** as "Other name of the client". Both then count as one.

## How the numbers are counted

- **Shortlisted, CVs shared:** the sum of the Client reports of all jobs of the client. A person counts on the first day they reached that stage on the job.
- **Selected:** reached Offered, Placed or Joined. **Offers accepted:** Placed or Joined.
- **Dropped out after the offer:** was at an offer stage and has left the process, on the day they left.
- **Days until feedback:** from Shared to the client's next answer (interview, rejection, offer). A candidate who said no is not feedback. If an approved point of the Memory Agent has the date of the e-mail, that date is used. Shared and answered on the same day is left out of the average: the stage was probably updated late.
- **Billed:** invoices of the period without GST, as in Finance. **Received:** money received in the period.
- **Days until payment:** all paid invoices of the client so far, as in Finance, not only those of the month.
- **Averages** need 5 cases, else "Not enough data".
- **Good to know** under the report says why a number can differ from another screen.

## The note before a call

- Open tasks on the client's jobs, open CRM follow-ups, client notes in Memory and notes on the jobs stand for "what we promised". Phone numbers and pay are removed.
- The questions come from fixed rules on ATS data: interviews without a result, feedback that is 3 days old or more, a missing joining date, a job without movement for 14 days, the main reason for rejection, terms that are not saved.

## New connector tools

| Tool | Input | Output |
|---|---|---|
| `ma_read_client_report` | `client`, and `month` or `from_date` and `to_date`; without `client` the list of clients | `people`, `feedback_days`, `waiting_now`, `reject_reasons`, `money`, `notes` |
| `ma_read_call_note` | `client` | `questions`, `jobs`, `waiting`, `interviews_without_result`, `open_tasks`, `written_notes`, `limits` |

```json
{"tool": "ma_read_client_report", "client": "Demo Client", "month": "2026-12"}
{"tool": "ma_read_call_note", "client": "Demo Client"}
```

`ma_read_today` has `client_reports_ready` on the first read of a month.

## Roll back

Revert the pull request. No data is left behind.

## Not done or not tested

- A person who was moved to a job of another client counts there, not here.
- Missing data, the weekly check of reasons and the report card of the Memory Agent: Wave 3B.
- Not tested: the live connector and real clients.
