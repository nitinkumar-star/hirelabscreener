# Matching Candidates v3: function first, nobody left out

Fixes the causes in `MATCHING_AUDIT.md`, steps 1 to 6. Step 7 (moving AI search to Google) is **not** in this release.

## What changed for the recruiter
| Before | Now |
|---|---|
| Only people with an AI vector could appear | Everybody the user may see is scored. The AI vector is 15 of 100 points, and is left out when it is missing |
| Tab empty when the AI account has no balance | Tab works, with a note: "AI search is off: Jina balance is finished" |
| Production, quality and purchase people ranked high for a sales job | Same function first. Nearby functions come after, marked "nearby function". Other functions are out of range, with the reason |
| "ABB" was not "ABB India" | One company matcher, shared with the Naukri Screener. "Tata Power" is still not "Tata Projects" |
| Skills and titles needed the exact phrase | Part credit for important words and for related skills in the skill dictionary |
| "Bangalore / Bengaluru" matched nobody; states did not work | Slash lists, spellings, states and NCR are understood. Same state, other city: `~` |
| 10% over budget was the limit | Up to 20% stays, marked. Above that: "N people fit but are over budget", with **Include them** |
| An excluded word in the skills hid a person | It hides only when it is in the current title or company. Elsewhere it is a flag |
| Empty fields were ignored in the score | They show as `?`, count low, and thin profiles are marked "check details" |
| No warning for old Not Interested / Not Suitable | Shown a little lower, with the stage and month |
| No reason on the row | Every row has a "Why:" line |

A company that is both a target and in the client's own group stays visible, flagged "client's group: check". People at the client itself are out of range.

**Naukri Screener:** reads "Current" on one line with the job on the next. A person now at an avoid company is skipped, as intended. Expect some verdicts to change. Its budget rule is unchanged (10%).

**AI account without balance:** one failed "no balance" call pauses the queue for 6 hours, then makes one try. No repeated calls and no new failed rows. The queue restarts at once after a successful call or a new key. A failed JD update no longer erases the last good JD vector.

## Score
Function 22, core skills 20, AI 15, experience 10, location 10, company 10, title 8, CTC 5. What the job does not ask for is not counted. After an AI check, the AI verdict carries 60%, as before.

## Test set: before and after
26 made-up people for an LV Sales job. `python test_match_audit.py` prints the full table.

| Person | Group | Rank before | Rank after |
|---|---|---|---|
| P01 Area Sales Manager @ Siemens | ideal | 6 | 1 |
| P02 Sales Manager LV @ ABB | ideal | 7 | 2 |
| P03 Key Account Manager @ Schneider | ideal | 8 | 3 |
| P04 Channel Sales Manager @ Legrand | ideal | 9 | 4 |
| P20 Sales Manager, 18.5 LPA | over budget <=20% | out | 5 |
| P05 Sr Sales Engineer @ C&S | ideal | 10 | 6 |
| P22 Area Sales Manager in Kolkata | wrong city | 19 | 7 |
| P23 Area Sales Manager in "Kochi, India" | wrong city | 11 | 8 |
| P06 Sales Manager @ regional panel maker | acceptable | 13 | 9 |
| P08 Project Sales Manager, exp 13 | acceptable | 22 | 10 |
| P07 Territory Manager @ Polycab | acceptable | 16 | 11 |
| P19 Cable Sales Manager | wrong product | 20 | 12 |
| P18 Solar Sales Manager | wrong product | 21 | 13 |
| P24 Sales Manager, only title + company | incomplete | 23 | 14 |
| P12 Tendering Engineer | nearby | 15 | 15 |
| P11 Application Engineer | nearby | 14 | 16 |
| P09 Business Development Manager | nearby | 17 | 17 |
| P10 Marketing Manager | nearby | 18 | 18 |
| P25 "Manager", nothing else | incomplete | 24 | 19 |
| P21 Sales Manager, 24 LPA | over budget >20% | out | out |
| P26 Sales Manager @ the client | client employee | 4 | out |
| P13 Production Manager @ C&S Electric | wrong function | 1 | out |
| P14 Quality Manager @ C&S Electric | wrong function | 2 | out |
| P15 Procurement Manager @ ABB India | wrong function | 5 | out |
| P16 Electrical Design Engineer | wrong function | 12 | out |
| P17 Service Engineer @ Siemens India | wrong function | 3 | out |

"out" = hidden, with the reason, unless "Out of range" is ticked.

## Files
- New: `modules/match_text.py` (company, city and function names), `modules/embed_guard.py` (no-balance pause), `test_match_text.py`
- Changed: `modules/match_rank.py`, `modules/matching.py`, `modules/card_facts.py`, `modules/naukri_screen.py`, `server.py` (embedding queue and JD vectors only), `index.html` (the tab)
- Tests changed: `test_match_audit.py`, `test_match_rank.py`, `test_matching.py`. Two old tests stated the old behaviour: empty fields ignored, and no vector means not listed. A third had its sample job title changed to a design role, because matching now checks function.
- Database: no change. No table or column was added, changed or removed.
- New query parameter: `include_over=1` on `GET /api/match/mandate/<id>/candidates`

## Deploy
1. Merge the pull request into `main`. Render deploys it if auto-deploy is on; otherwise press **Manual Deploy**.
2. Reload the ATS in the browser with Ctrl+Shift+R.
3. No setting to change. **Do not switch the embedding provider to Google yet:** old and new vectors cannot be compared, so AI search would go off for every job.

## Check on screen
1. Open a sales job, then **Matching Candidates**. The first people should be in sales now.
2. The yellow note about the AI balance is there and the list is not empty.
3. The strip "What this job is ranked on" shows the right function, experience, budget and cities. If it says "not clear from the job title", make the job title clearer.
4. If the "over budget" bar shows, press **Include them**, then **Take them out**.
5. Tick **Out of range**: each person has a reason.
6. Naukri Screener: run one page and check a person who works at a target company.

## Roll back
In Render: **Events**, pick the previous deploy, **Rollback**. Or revert the merge commit on GitHub. There is no database change to undo.

## Not fixed or not tested
- Google vectors (step 7): needs a trial on 50 people and the owner's approval first. One test stays marked as an expected failure for it.
- Not run on the live database. Tested with made-up people only; function is read from titles with fixed rules, so unusual titles can be misread. Those with an unclear title are never hidden for it.
- Speed: 3,000 made-up people score in about 1.4 seconds on the test machine. Render was not measured.
- No real call was made to Jina, Google or DeepSeek.
- AI check results from before this release are void, because the budget rule changed. Press **AI check** again where needed.
- The candidate's own **Job Matching** tab still uses the vector only, so it needs a working AI account.
- `test_mcp_memory.py` and `test_mcp_server.py` were skipped on the test machine.
