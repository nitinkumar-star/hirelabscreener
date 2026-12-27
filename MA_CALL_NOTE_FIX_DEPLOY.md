# Memory Agent: call note, found in the live test

- The question about rejection reasons is asked only with 5 or more written reasons in 90 days, and only if one reason has at least 40% of them. It counts the rejections with a written reason, not all.
- Open jobs show their location.
- "Feedback chaser sent to ..." lines, written by the ATS itself, are no longer shown as notes of the team.

Changed: `modules/ma_client_report.py`, `mcp_server.py` (1.22.2), `test_ma_client_report.py`. No data and no table is changed.

Check: MA Desk, Clients, Note before a call. Roll back: revert the pull request.
