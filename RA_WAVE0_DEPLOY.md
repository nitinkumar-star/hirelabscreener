# Research Agent, Wave 0: old screenings are never deleted

Saving a new Naukri screening used to delete screenings older than 60 days. The first ones would have gone on 23 January 2027.
That delete is removed. **Deploy this before 23 January 2027.**

## What changed
- Screened cards are kept permanently.
- The long AI instructions repeat with every batch. Each distinct text is now stored once. Exports show the same instructions as before.
- If the shared copy cannot be stored, the batch keeps its own copy, as before. Screening itself is not affected.
- The text on the Job Breakdown card says "kept permanently". `GET /api/screen-runs` returns `keep_days: null`, meaning no limit.

## Database (additions only)
- New table `ext_screen_prompts`
- Two new indexes on `ext_screen_runs`, so the history stays fast as it grows
- Old screenings are not changed or moved

## Expected size for 100,000 cards
Measured with made-up cards of realistic length: about **206 MB**, against 314 MB the old way. Every database backup grows by the same amount.

## Files
`modules/screen_runs.py`, `index.html` (one line), `SCREENER_EXPORT.md`, `test_screen_v2.py`, this note.
No new routes, screens or connector tools.

## Check on screen
1. Open a job, then **Job Breakdown**, then **Naukri screening analyses**. It says "kept permanently" and the old analyses are listed.
2. Screen one Naukri page. The new analysis appears in the list.
3. Export it with **.md**. "The exact instructions the AI got" is filled in.

## Roll back
Revert the pull request. Two things to know:
- After 23 January 2027 the old version starts deleting old screenings again at the next screening.
- The old version cannot show the AI instructions of screenings saved by this version. They come back when this version is deployed again.

## Not in this wave
A warning on screen when a screening could not be saved. Today it is only logged; this comes with Wave 1.
