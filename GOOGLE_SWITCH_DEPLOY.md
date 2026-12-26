# Google profile AI: switch and way back

The AI part of the match score (15 of 100 points) and AI search move from Jina to
Google `gemini-embedding-2`, one workspace at a time. **Deploying changes nothing.**
The main admin starts it on `/admin/google-ai`.

## What the page does

1. **Start reading.** Google reads every JD and profile in the background. Matching keeps the old scores. The page shows progress, cost so far and the estimated rest. It can be paused, and goes on after a restart.
2. **Switch to Google.** Opens when everybody is read. Takes about a minute.
3. **Go back to the old AI.** The old scores come back. Switching to Google again later costs nothing for people already read.

After the switch, new people and JDs are read by Google automatically.

## What is sent to Google

Work details, CV text and JDs. Phone numbers, e-mails, links, birth date and parents'
names are removed, and for profiles in the ATS the person's name; for JDs the client's name.
Other private details inside a CV can remain. The Chrome extension's score reads the
open page: phones and e-mails are removed, but the ATS does not know the name there.

## Files

- `modules/embed_google.py` (new): state, build, swap, page. Tables `embed_switch`, `embed_slots` (additive).
- `server.py`: `get_setting` answers with Google's key, URL and model for a workspace on Google; vectors are stamped with the model that made them; similarity is put on the old scale.
- `modules/matching.py`, `modules/assistant.py`: same scale. `modules/embed_trial.py`: shares the text and call code; closed after the switch.
- `modules/app_nav.py`, `modules/__init__.py`: registration.
- Tests: `test_embed_google.py`.

## The score scale

Google's similarity numbers are on another scale. At the end of the build the average and
spread are measured on the workspace's own people and JDs and mapped to the old scale, so
the job mail cut-off (70) and the extension's score keep about the same meaning.

## Check after the switch

1. The page says "In use now: Google" and nearly everybody has an AI score.
2. Open Matching Candidates of two known jobs. The order should look sensible.
3. Run one AI search.
4. Add a test candidate; the score appears within a few minutes.

## Roll back

Press **Go back to the old AI** first. Only then roll the code back on Render: the old
code cannot use Google's vectors. People added after the switch have no AI score on the
old AI until its account has balance; Matching still finds them through the other fields.

## Known limits

- "Knowledge Base" indexing in Settings is closed while a workspace is on Google (its texts contain names and e-mails).
- The other workspace is switched separately, with its own cost.
- If the Google balance ends, AI search says so and matching goes on with the other fields.
