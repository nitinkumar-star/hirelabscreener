# Research Agent, Wave 4B: "RA suggested" people

RA picks a person who is already in the ATS and writes one line of reason. The recruiter decides. No AI call, no cost.

- **Matching Candidates:** suggested people stand first, with RA's reason. The buttons are **Add to job** and **Not a fit**. The score does not change. Over-budget or other-city people are shown too, with that reason.
- **RA never adds anyone.** The person goes on the job only when a recruiter or admin clicks.
- **The reason stays:** in the RA tab, and after Add to job also in the person's history.
- **RA tab, card "RA suggested"** (company admins): who was suggested, what the recruiter said, **Take back**. It also names recruiters of the job who cannot see a person, because that person is on a job that is not theirs.
- **Report card:** suggested, added, not a fit, waiting, taken back.

## Limits
- At most 10 suggestions wait per job. The reason has 10 to 200 characters, without phone or e-mail.
- Refused: people already on this job, marked "Not a fit" for it, or rejected by this client before; jobs that are not active.

## Who can do what
| | Company admin | Recruiter | Freelancer |
|---|---|---|---|
| Suggest, take back, RA tab card | yes | no | no |
| See a suggestion and answer it | all jobs | assigned jobs, and only people they may see | no |

The access rules (`modules/access.py`) did not change. The two buttons use their own route, which works only for an open suggestion of the recruiter's own job.

## Files
- New: `modules/ra_suggest.py`, `test_ra_suggest.py`, this note
- Changed: `modules/matching.py`, `modules/ra_pack.py`, `modules/__init__.py`, `index.html`, `ra-desk-ui.js`, `mcp_server.py`

## Database
One new table, `ra_suggestions`. Nothing else changes.

## Deploy
Merge the pull request, wait for Render, reload the ATS with Ctrl+Shift+R.

## Check on screen
1. Let RA suggest one person for an active job.
2. Open the job, **Matching Candidates**: the person is first, with the reason.
3. Log in as the recruiter of that job and click **Add to job** or **Not a fit**.
4. As admin, open the **RA** tab, **RA suggested**: the answer and the reason are there.

## Connector tools (version 1.12.0, company admins only, both follow the write switch)
| Tool | Input | Output |
|---|---|---|
| `ra_suggest_candidate` | `mandate_id`, `candidate_id`, `reason` | `suggestion` (with `not_seen_by`), `open`, `limit`, `note` |
| `ra_remove_suggestion` | `mandate_id`, `candidate_id` | `removed`, `open`, `limit` |

Examples (made-up):
```json
{"tool": "ra_suggest_candidate", "arguments": {"mandate_id": 101, "candidate_id": 2001, "reason": "Sold MCCB to panel builders in Pune for six years"}}
{"tool": "ra_remove_suggestion", "arguments": {"mandate_id": 101, "candidate_id": 2001}}
```
To see the marks of a job: `ats_read` with `/api/ra/mandate/101/suggestions`.
For the skill: suggest only people whose profile was read. Say in the reason when budget or city does not fit. Tell the admin about names in `not_seen_by`.

## Roll back
Revert the merge commit on GitHub. The table stays and is not used.

## Not done, not tested
- Not tested with live data or the real Claude connector.
- **Older limit, not changed:** for people in the Central Database who are not suggested by RA, a recruiter gets "Not found" from **+ Add** and **✕** on Matching Candidates, because the access rules block it. Company admins are not affected.
