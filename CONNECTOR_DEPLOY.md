# Claude connector inside the ATS (Dec 2026)

The Claude / Duet connector (MCP) now runs inside the main ATS service at
`/connector/mcp`. The separate `hirelab-mcp` Render service and repo are no
longer needed once you switch over.

## Why

* One copy of `mcp_server.py`: no more stale copy in the `hirelab-mcp` repo.
* Tools call the ATS in process: no second HTTPS hop, no second cold start.
* Same safety: the connector signs in as the service account and goes through
  the real ATS routes, so login checks and company isolation still apply.

## Switch over

1. On the **ATS** Render service (`hirelab-screener`) add these environment
   variables (copy the values from the `hirelab-mcp` service):
   * `MCP_SECRET`
   * `ATS_USERNAME`, `ATS_PASSWORD`
   * `MCP_ALLOW_WRITES`, `MCP_ALLOW_MEMORY_WRITES` (if you had them)
   * `ATS_BASE_URL` is not needed.
2. Deploy. The log shows `[connector] Claude connector mounted at /connector/mcp`.
3. Open `https://<ats-host>/connector/health`: `status` should be `ok`,
   `version` `1.6.0`.
4. In Claude (claude.ai, Settings, Connectors) remove the old HireLab connector
   and add a custom connector with URL `https://<ats-host>/connector/mcp`.
   Sign in with `MCP_SECRET`. Start a new chat so Duet sees the tools.
5. After a few days of normal use, suspend the `hirelab-mcp` Render service.

Without `MCP_SECRET` on the ATS, nothing is mounted (all `/connector/*` paths 404).

## Tests

`pytest test_mcp_connector.py test_mcp_server.py test_mcp_memory.py -q`

## Personal sign-in (1.6.0)

Each person adds `https://<your ATS>/connector/mcp` in their own Claude and signs in with their
**own ATS username and password**. Claude then sees only their positions, and profiles it adds
carry their name. A new password or a closed account ends the connection at once.

- Adding profiles needs `MCP_ALLOW_WRITES=true` (as before). It applies to everyone who connects.
- The connector secret still works, under "Use the connector secret instead". It gives the
  service account's full access, so do not hand it to sourcers.
- This works only on the ATS address above, not on the older separate `hirelab-mcp` service.

## CV files (1.23.0)

Claude could add a candidate but not the CV file, because a tool call carries only text. The new
`cv_upload_link` tool gives a private link that works for 30 minutes:

- Claude sends the file there itself when it has the file (its network settings must allow the ATS
  address), or you open the link and choose the file.
- With a candidate id the CV goes on that profile; an older CV is kept. Without one, each CV makes a
  new candidate on the chosen job or in the Central Database.
- The link works as the person who asked for it, with that person's access only. It needs
  `MCP_ALLOW_WRITES=true`. No new setting and no database change.
- Only on `https://<ats-host>/connector/mcp`, not on the old `hirelab-mcp` service.
- Start a new chat after the deploy so Claude sees the tool.
