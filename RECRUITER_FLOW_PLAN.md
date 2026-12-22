# Recruiter flow: owner, sourcer, caller

Owner opens a position and picks a sourcer and a caller. The sourcer adds profiles with
Claude. The candidate gets a WhatsApp intro from the caller's number, AI carries the chat,
an interested candidate gets a call with the caller, the caller submits to the client.

| Phase | What | State |
|---|---|---|
| 1 | Roles, caller assignment, personal Claude sign-in, duplicate stop, call list with results and deadlines, handover | Built (`modules/call_desk.py`) |
| 2 | WhatsApp base on Meta's test number: number per caller, inbox, message status, intro template, STOP, chat moves with the caller | Built (`modules/wa_desk.py`, `WHATSAPP_SETUP.md`) |
| 3 | Coexistence (phone app + ATS), "WhatsApp Connect", automatic intro with daily limits | Next. Needs Meta approval |
| 4 | AI conversation, details captured, call booked at the candidate's time, handover summary | |
| 5 | Client submission from the ATS, daily report, performance, cost per position | |

Decided: API directly from Meta (HireLab as its own Tech Provider); one number per caller on a
company SIM; chat in both phone and ATS; intro fully automatic; AI never tells the budget, and
the client's name only where the position allows it; AI stops when the caller types.

## Phase 1: how it behaves

- **Who picks whom.** Owner or admin: everyone. Sourcer: the caller of the position or of one
  candidate, until that candidate has been contacted. After that, owner or admin only.
- **When a call appears.** A profile added after the position got its caller, or a candidate
  moved to Interested whom nobody has called since. Older profiles only if the box is ticked.
- **Deadline.** 4 working hours, Mon-Sat 10-19. Late after 15 minutes (caller is told), owner and
  admins told after 60. Admins change these under Call Desk > Deadlines.
- **Closing a call** needs a result. No answer: tried again after 3 working hours, 3 times, then
  the owner is told.
- **Handover** (Call Desk > Hand over) moves open calls, notes and results, and removes the old
  caller's access to those positions. It does not close their ATS login.
- Positions on hold or closed make no calls and no alerts.

No new environment variables. Tables are created on start. Tests: `pytest test_call_desk.py test_mcp_connector.py`.
