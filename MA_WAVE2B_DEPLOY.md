# Memory Agent, Wave 2B: money after joining

## Files

- New: `modules/ma_money.py`, `test_ma_money.py`
- Changed: `modules/ma_joining.py` (calls 30 and 60 days after joining), `ma-desk-ui.js` (tab Money), `modules/ma_today.py` (money in the daily read),
  `modules/access.py` (tasks of the Memory Agent are seen only by the person they are assigned to), `modules/tenant_guard.py`, `modules/__init__.py`,
  `mcp_server.py` (1.20.0), `test_ma_points.py`
- New tables: `ma_client_terms`, `ma_money_people`. New columns in the tables of Wave 2A: `ma_joining_settings.after_calls`, `ma_joining_calls.still_there`.
- `finance.py` is used, not changed. Payment days are kept in one place, the client list of Finance.

## Deploy

1. Merge the pull request. Render deploys by itself.
2. In Claude, disconnect and connect the HireLab connector again, so that the new tool appears.

## Check on screen

1. **MA Desk, Money, To invoice:** people who joined and have no invoice. Press **No invoice needed** for old ones that are settled; **Undo** is right there.
2. **Payments:** invoices that are overdue or due within 7 days. Compare one with Finance.
3. **Guarantee:** the end of the guarantee for everybody who joined.
4. **Client terms:** save payment days, guarantee days and when to invoice for each client. The mark "Assumed" goes away.
5. **Joining:** "Also call 30 and 60 days after joining" is off. Press it only if you want these calls.

## How it behaves

- **An invoice is never made, changed or sent.** Only a task "Make the invoice" for the admin.
- **Tasks run only after Start on the tab Joining.** The lists on the tab Money work without it.
- **Invoice task:** for people who move to Joined after Start; due on the day in the client's terms. It closes when a tax invoice for the person exists. A proforma does not count. If there is already an open invoice task, no second one is made.
- **Guarantee task:** 15 days before the end, once for each end date.
- **Guarantee days:** days changed by hand on the person come first, then the client's terms, then 90 as an assumption.
- **Due date:** a date written on the invoice comes first, then the client's payment days, then the general setting of Finance.
- **Calls after joining:** they also start for people who joined less than 60 days ago. They ask "Do they still work there?". A no stops the calls and shows "Has left" under Guarantee.
- **Joining day passed, but the stage is still Placed:** shown with "Check the stage".
- **Company admins only.** The team member who makes the calls sees no money.

## New connector tool

| Tool | Input | Output |
|---|---|---|
| `ma_read_money_points` | `view` (now, invoice, payments, guarantee, terms), `offset` | `counts`, `overdue_amount`, and the rows; `terms` on a row means "assumed", `check` and `left` need the user |

```json
{"tool": "ma_read_money_points", "view": "now"}
```

- `ma_save_call_result` has one more input, `still_there` (yes, no), for calls after joining.
- `ma_read_today` now has `money`: guarantee, payments and missing invoices, the most urgent first.
- Terms and "No invoice needed" can be changed on the screen only.

## Roll back

Revert the pull request. The new tables and columns stay and disturb nothing. Open tasks "Make the invoice" and "Guarantee ends" stay in Tasks and can be deleted there.

## Not done or not tested

- Finance treats a person as invoiced when any invoice carries the same name. Two different people with one name can therefore hide each other in "To invoice".
- If the invoice carries another client name than the job, save the payment days under the name on the invoice.
- Not tested: the live connector and real invoices.
