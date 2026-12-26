# Google AI trial (step 7, part 1)

Compares the old profile AI (Jina) with Google (`gemini-embedding-2`) on 50 people and 2 real jobs, before anything is switched.

**Matching does not change.** Its vectors, scores and settings are only read. Google's vectors go to a separate table.

## Page
`/admin/google-trial`, main admin only, for the workspace you are in.

1. Choose two jobs and press **Start trial**. Keep the page open. If it stops, press **Continue**; people already read are not sent or billed again.
2. Each job shows both orders side by side, how often a shortlisted person stands above a "Not Suitable" one, and the people the old AI never read.
3. Press which order you would call from.

The people (25 a job): up to 10 shortlisted, up to 8 marked not suitable, the rest of the same function, first those without an old AI score. "Not interested" and client rejections are not used as wrong profiles.

## What Google gets
Work details and CV text (first 6,000 characters) and the two JDs, with the `gemini_api_key` already in the ATS. Name, phone, e-mail, links, birth date and parents' names are removed, and the client's name in the JD. The removal works by pattern, so other private details written inside a CV can remain. Use a key with billing on.

## Cost
$0.20 per 1M tokens: a few cents for the trial. The page shows the counted tokens and the estimate for the whole workspace.

## Files
New: `modules/embed_trial.py`, `test_embed_trial.py`, this note.
Changed: `modules/__init__.py` and `modules/app_nav.py` (one line each), `server.py` (price of this model in the AI cost meter).
Database: two new tables, `embed_trials` and `embed_trial_vecs`.

## Deploy
Merge the pull request. The ATS restarts for about a minute.

## Roll back
Revert the merge commit. The two tables can stay; nothing else reads them.

## Not tested
A real call to Google: the tests use a stand-in. The request follows Google's public API description.
