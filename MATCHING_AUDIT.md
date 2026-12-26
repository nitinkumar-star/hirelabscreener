# Matching Candidates: audit (26 Dec 2026)

> **Update, Dec 2026:** steps 1 to 6 of the plan are done. See `MATCHING_V3_DEPLOY.md`. The text below describes the code as it was before.

Phase 1, read-only. No application code was changed. This repository is public, so client names, candidate names and database counts are left out. Every profile below is made up.

**Main finding.** The list is wrong for two separate reasons.
1. **People are missing** because matching depends completely on the AI vector, and the AI account has no balance.
2. **The order is wrong** because nothing checks the person's function, and company, skill and title only match word for word. More balance, or another AI provider, does not fix the order.

## How it was checked
- Existing tests: **603 passed, 0 failed**, across 61 test files (two of them skip themselves here, and one test in a third file is skipped).
- New file `test_match_audit.py`: 27 failing checks plus 1 guard ("Tata Power" is not "Tata Projects"), which passes. The failing checks are marked "expected to fail", so the suite stays green. See them fail with `pytest test_match_audit.py -q --runxfail` (27 failed, 1 passed).
- The live system was read (never written) for one active LV Sales job: its breakdown, its score spread and the first 55 people on its list.

## Causes from the brief

| # | Cause | Result | Proof | Effect on the recruiter | Severity |
|---|---|---|---|---|---|
| 1 | Nothing is shown when the AI account has no balance | **Partly right** | `matching.py:270`, `test_c01`. Only jobs **without a stored JD vector** go empty. Jobs that have one still work. | New jobs, and jobs whose JD was edited, show an empty tab and a misleading "try again in a minute" | High |
| 2 | People without a vector never appear | **Confirmed** | `server.py` `_search_rank` selects only rows with a vector. `test_c02` | About a third of the database is invisible. The tab says this "fills up automatically", which is not true today | High |
| 3 | Failed embeddings are retried for ever | **Confirmed** | `_is_retryable_embed_error` does not know HTTP 402, so each job is tried 6 times. `_reconcile_missing_embeddings` queues the same people again after 6 hours. Two `test_c03` tests | The queue fills with failures. No direct effect on the list | Medium |
| 4 | No function check | **Confirmed** | `match_rank.score` has no function part. `test_c04`. Live: at least 7 of the first 55 are design, electrical, service or commissioning engineers, one of them at place 7 | Wrong people on top | **Critical** |
| 5 | Company names must match word for word | **Confirmed** | `match_rank.py:287-289`. Six `test_c05` checks. Live: 12 of the first 55 work at a target company and got no bonus | Target-company people sink. The avoid list can miss the client's own staff | High |
| 6 | Core skills must match as a full phrase | **Confirmed** | `Haystack.has`. `test_c06`. Live: 50 of 55 people score 0 of 5. One of them lists "LV Switchgear Sales" as a skill | The skills part (25 points) is almost always 0, so it separates nobody | **Critical** |
| 7 | Fitting titles must match as a full phrase | **Confirmed** | `match_rank.py:247`. `test_c07`. Live: 0 of 55 people got a title match | The title bonus never works | High |
| 8 | "Bangalore / Bengaluru" becomes one city | **Confirmed**, only when the job's own location is empty | `match_rank.py:122`. `test_c08`. The Naukri Screener splits the job's own field, but not the breakdown's list | Local people are marked "relocation" | Medium |
| 9 | Empty fields are left out of the score | **Partly right** | `match_rank.py:306-311`. `test_c09`. A blank profile beats a complete one that has two small gaps, on a job without core skills. In the test set, blank profiles stayed low | Thin profiles sometimes rank too high, and nothing tells the recruiter to check them | Medium |
| 10 | Hard filters hide good people | **Confirmed** | Excluded word: `match_rank.py:298`, any skill such as "sales to EPC" puts a person out. Budget: `match_rank.py:203`, cut at 10%. Two `test_c10` tests. The experience rule (1 year below, 2 above) looks reasonable | Good people are hidden | High |
| 11 | Two-line Naukri card | **Confirmed** | `card_facts.py:84` returns the bare word "Current". Three `test_c11` tests | A target employer becomes "ok". An avoid employer becomes "avoid_past", so the Skip does not happen | High |

## Causes that were not on the list

| # | Cause | Proof | Effect | Severity |
|---|---|---|---|---|
| A | "Kochi, India" or "Remote, Chennai" counts as **open to any city** | `match_rank.py:215`. `test_a`. Seen live twice | People from far away get full location marks | High |
| B | A **state** as job location ("Gujarat") matches no city | `test_b`. Two active jobs use a state | Everybody in the state is marked "relocation" | High |
| C | A person marked Not Suitable or Not Interested gets a warning only if that old job is still **active** | `matching.py:142`. `test_c`. Live: 19 of the first 55 have such a stage and no warning flag | The recruiter calls people who already said no | High |
| D | A failed JD embedding **erases the good JD vector** | `_store_mandate_vec` writes NULL. `test_d` | While the balance is finished, editing a JD empties that job's tab | High |
| E | If the AI provider changes, vectors of another size are silently ignored | `_search_rank`, `len(vec) != d`. `test_e` | **Changing provider in Settings alone would empty every list** | Critical for the Google move |
| F | Vectors are always labelled "jina" | `server.py` `EMBEDDING_MODEL`. `test_f` | Old and new vectors cannot be told apart during a move | High for the Google move |
| G | The background job that builds JD vectors ignores a company-only key | `_backfill_mandate_jd`. `test_g` | JD vectors may be built only when somebody opens the tab | Medium |
| H | Only the closest 400 people by AI score get the full score | `matching.py:58, 418`. Live: the "out of range" count changed when more rows were asked for | A fitting person outside that group never appears, and the counts are not real totals | High |
| I | Staff of the client are only flagged, not removed | `match_rank.py:292`. Test set: P26 is at place 4 | The recruiter may call the client's own employee | High |
| J | A breakdown can list one company group under both target and avoid | Seen live | Today word-for-word matching hides the conflict. **Fixing cause 5 alone would hide all staff of that company** | Decision needed |

## Test set: ranking today

Job: Area Sales Manager LV, Bangalore, 5-12 years, up to 16 LPA. The AI similarity was set by hand, in the range seen live, because the AI service cannot be reached from the test. Parts = role / skills / experience / CTC / location.

| Place | Person | Group | Score | Parts | Flags or reason |
|---|---|---|---|---|---|
| 1 | P13 Production Manager @ C&S Electric | wrong function | 71.2 | 78/0/100/100/100 | target co. |
| 2 | P14 Quality Manager @ C&S Electric | wrong function | 70.4 | 76/0/100/100/100 | target co. |
| 3 | P17 Service Engineer @ Siemens India | wrong function | 70.4 | 76/0/100/100/100 | target co. |
| 4 | P26 Sales Manager @ the client | client employee | 69.8 | 87/0/100/100/100 | works at the client |
| 5 | P15 Procurement Manager @ ABB India | wrong function | 69.2 | 73/0/100/100/100 | target co. |
| 6 | P01 Area Sales Manager @ Siemens | ideal | 68.6 | 84/0/100/100/100 |  |
| 7 | P02 Sales Manager LV @ ABB | ideal | 68.6 | 84/0/100/100/100 |  |
| 8 | P03 Key Account Manager @ Schneider | ideal | 68.6 | 84/0/100/100/100 |  |
| 9 | P04 Channel Sales Manager @ Legrand | ideal | 67.4 | 81/0/100/100/100 |  |
| 10 | P05 Sr Sales Engineer @ C&S | ideal | 67.4 | 81/0/100/100/100 |  |
| 11 | P23 Area Sales Manager in "Kochi, India" | wrong city | 67.4 | 81/0/100/100/100 |  |
| 12 | P16 Electrical Design Engineer | wrong function | 66.2 | 78/0/100/100/100 |  |
| 13 | P06 Sales Manager @ regional panel maker | acceptable | 65.4 | 76/0/100/100/100 |  |
| 14 | P11 Application Engineer | nearby | 64.2 | 73/0/100/100/100 |  |
| 15 | P12 Tendering Engineer | nearby | 64.2 | 73/0/100/100/100 |  |
| 16 | P07 Territory Manager @ Polycab | acceptable | 63.0 | 70/0/100/100/100 |  |
| 17 | P09 Business Development Manager | nearby | 63.0 | 70/0/100/100/100 |  |
| 18 | P10 Marketing Manager | nearby | 61.0 | 65/0/100/100/100 |  |
| 19 | P22 Area Sales Manager in Kolkata | wrong city | 60.4 | 81/0/100/100/30 | relocation |
| 20 | P19 Cable Sales Manager | wrong product | 59.8 | 62/0/100/100/100 |  |
| 21 | P18 Solar Sales Manager | wrong product | 58.6 | 59/0/100/100/100 |  |
| 22 | P08 Project Sales Manager, exp 13 | acceptable | 58.2 | 73/0/60/100/100 | exp high |
| 23 | P24 Sales Manager, only title + company | incomplete | 53.5 | 87/0/?/?/? | experience not known; CTC not known; location not known |
| 24 | P25 "Manager", nothing else | incomplete | 49.8 | 81/0/?/?/? | experience not known; CTC not known; location not known |
| 25 | P20 Sales Manager, 18.5 LPA | over budget <=20% | 44.0 | 81/0/100/0/100 | Current CTC 18.5 LPA is over the 16 LPA budget |
| 26 | P21 Sales Manager, 24 LPA | over budget >20% | 44.0 | 81/0/100/0/100 | Current CTC 24 LPA is over the 16 LPA budget |

Four of the first five places are wrong-function people. The fifth is the client's own employee. The best sales person is at place 6.

## Moving from Jina to Google

- The code already has a Google key setting, but the vector engine is written for Jina. **Do not change the provider in Settings yet** (causes E and F).
- Suggested model: `gemini-embedding-2`. Google names it as the replacement for `gemini-embedding-001`, which is due to shut down in May 2028. Source: [deprecations](https://ai.google.dev/gemini-api/docs/deprecations).
- Vectors from different models cannot be compared, so every candidate and every JD must be embedded again.
- Price listed for text: $0.20 per million tokens, or $0.10 in batch mode. Source: [pricing](https://ai.google.dev/gemini-api/docs/pricing). At about 1,500 tokens per profile this is roughly **1 US dollar for the whole database, once**. This is an estimate; measure it on 50 people first.
- Use a **paid** Google key. The pricing page says free-tier content is used to improve Google's products, and CVs are personal data. Confirm this on the live page before starting.
- Not tested: a real call to Google.

## Fix plan, most useful first

| Step | What | Fixes | Risk |
|---|---|---|---|
| 1 | One shared company, city and state matcher, for matching and the Screener. Two-line Naukri card | 5, 8, 11, A, B, I, J | Low. Pure functions with tests |
| 2 | Function from the **current role**: main, nearby, other | 4 | Medium. Unclear titles such as "Assistant Manager" need the skills or CV as a second source, else "check details" |
| 3 | Partial credit for skills and titles, using the skill dictionary | 6, 7 | Medium. Too loose would lift wrong people. The test set guards this |
| 4 | Budget, excluded words, incomplete profiles, old rejections, one-line reason | 9, 10, C | Low |
| 5 | Score everybody with normal fields. The AI score becomes a bonus, not the entry gate. Clear "AI search is off" message | 1, 2, H | Medium. Speed must be measured on a database of the live size |
| 6 | Stop retrying when there is no balance. Keep the old JD vector on failure | 3, D, G | Low |
| 7 | Google vectors stored **beside** the Jina ones, switched over when complete | E, F | Medium. Needs approval of the cost. Rollback = switch back |

Steps 1 to 6 need no AI account. Step 7 can come last.

Two existing tests describe the old behaviour and must be updated, not just kept passing: `test_unknown_fields_are_left_out_not_punished` (cause 9) and the "no vector -> cannot be ranked" check in `test_matching.py` (cause 2).

## Decisions

Already taken by the owner: Project Sales and Key Account count as Sales. Application and Tendering are "nearby". Service is out of the main list. Up to 20% over budget stays visible. Jina is replaced by Google.

Open:

| # | Question | Recommendation |
|---|---|---|
| 1 | People more than 20% over budget who fit otherwise | A line above the list: "N people fit but are over budget. Include them?" One click adds them to the view, marked with the amount |
| 2 | A company that is in both target and avoid (cause J) | Keep the people, flag "same group as the client: check". Only the client itself is blocked |
| 3 | People who were Not Interested or Not Suitable on an old job | Keep them, a little lower, with the old stage and date shown |
| 4 | Embedding everybody again with Google | Yes, after a 50-person trial that shows the real cost |

## Not tested
- Live: only one job was looked at in detail. The first request to its tab returned HTTP 502 and the second worked. The cause of the 502 was not found.
- The 85 sampled Naukri cards were not available, so the "14 of 85" figure was not repeated.
