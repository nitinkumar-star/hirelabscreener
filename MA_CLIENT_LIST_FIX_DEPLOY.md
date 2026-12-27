# Memory Agent: the candidate pool is not a client

An old closed job has "Central Database" as its client name, so MA Desk showed the candidate pool as a client.

- Changed: `modules/ma_limits.py` (the client list of Clients and Client limits), `modules/ma_money.py` (Client terms), `modules/ma_points.py` (the name), `mcp_server.py` (1.22.1), `test_ma_client_report.py`
- No data and no table is changed. The old job and its people stay as they are.
- Check: MA Desk, tabs Clients, Client limits and Money (Client terms): no "Central Database".
- Roll back: revert the pull request.
