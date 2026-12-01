# Matching Candidates v2: rank on fit, not only on the vector

The **Matching Candidates** tab of a job used to rank people by one number: how close their vector was to the JD vector. Now the vector only finds the closest people. The ranking comes from parts a recruiter can read.

## What changed for the recruiter
- **Match score** (0–100) built from:

  | Part | Weight | Basis |
  |---|---|---|
  | Role | 40 | Vector similarity compared with the whole database for this JD. 50 = average. Gets +10 when the designation is one of the breakdown's fitting titles. |
  | Skills | 25 | Core items found in the profile or resume. Items come from the Job Breakdown's CORE list (with synonyms), or from must-have skills, plus every AND-group of the boolean string. |
  | Exp | 15 | Experience against the job's band |
  | CTC | 10 | Current CTC against the budget |
  | Loc | 10 | Current or preferred city against the job's cities. Handles aliases (Bengaluru = Bangalore) and NCR. |

  A part that cannot be judged (the job has no limit, or the candidate's field is empty) shows as `?` and is left out of the weighting.

- **Out of range** people are hidden by default. Tick "Out of range" to see them, listed below everyone in range with the reason. A person is out of range when any of these is true:
  - experience is more than 1 year below or 2 years above the band
  - current CTC is more than 10% over budget
  - current company is on the breakdown's avoid list
  - an excluded boolean term appears in their current role or skills
  - the same client already rejected them (Client Rejected on Paper / after Interview, on any job of that client)
- **✕ Not a fit**: hides the person from this job only. The optional reason is shown to the AI check as a past decision. **Undo** brings them back.
- **AI check top 30**: DeepSeek reads the top 30 in-range profiles with the Naukri Screener's rubric (same prompt, breakdown, screening rules and past decisions). Numbers and the final verdict come from code. The AI's score carries 60% of the match score from then on. A SKIP caps the score at 44.
  - Results are kept. Re-opening the tab costs nothing.
  - A result is voided when the job, its breakdown or its rules change, or when that person's profile changes.
- **Flags** on each row: `relocation`, `exp high`, `CTC slightly above budget`, `expects 30 LPA`, `target co.`, `works at the client`, `was not suitable`, `mentions EPC`.
- **"What this job is ranked on"** strip: shows the limits in use, and gives a tip when the experience band or budget is missing.

## JD vector text (v5)
The JD vector is now built without three things:
- **Excluded terms.** An embedding has no NOT, so "Excluded: EPC" pulled EPC profiles closer.
- **The client's name.**
- **CTC numbers.**

Code applies these instead. Prompts (Naukri Screener, AI check) still get the full JD text. `JD_TEXT_VERSION` 4 → 5: the background job re-embeds every mandate once (one Jina call each). The Matching tab also rebuilds a stale JD vector when it is opened.

## Not changed
- **Candidate vectors.** No re-embedding of the candidate database.
- **The candidate → "Job Matching" tab.** It still ranks by vector only.
- **Jina retrieval mode** (`task: retrieval.query / passage`). Not switched on. It needs every candidate re-embedded. Use the admin **Diagnose** button's side-by-side test first.

## API
| Route | What |
|---|---|
| `GET /api/match/mandate/<mid>/candidates?limit=&min=&show_out=1&show_hidden=1` | ranked list. Each row has `score`, `rule_score`, `vector_score`, `parts`, `skills`, `flags`, `out_of_range`, `why_out`, `ai`, `not_a_fit`. |
| `POST /api/match/mandate/<mid>/feedback` `{candidate_id, verdict: no\|clear, reason}` | Not a fit / undo |
| `POST /api/match/mandate/<mid>/ai-check` `{candidate_ids: [...≤30]}` | AI check (DeepSeek; uses the Naukri Screener rate limit) |

New tables (additive): `match_feedback`, `match_ai_checks`.

## Files
- `modules/match_rank.py`: the score (pure functions)
- `modules/matching.py`: routes
- `server.py`: `mandate_jd_text(m, for_embedding=...)`, `JD_TEXT_VERSION = 5`
- `index.html`: the tab
- Tests: `test_match_rank.py`, `test_matching.py`
