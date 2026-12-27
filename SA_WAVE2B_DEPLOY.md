# Screening Agent (SA), Wave 2B: control of the Naukri Talent Map

Screen: sidebar, **Naukri Talent Map**. Company admins only. Claude can do none of the three things below.

## What is new
1. **Nearby functions** (box under the list): for each job function, tick which functions are near it. **Show the effect** says how many people join and leave the map; **Save the list** applies it. **Back to the original list** restores the start. It changes only this map. Matching Candidates keeps its own list.
2. **Delete this person** (button on each person): shows what goes and what stays, then asks. It cannot be undone.
3. **AI for unclear functions** (box): shows the number of people and the highest expected cost. Nothing is sent before **Yes, run**. Keep the page open; **Stop** ends it after the call that is running. Answers appear under **Check tag**.

## Deleting a person
| Goes | Stays |
|---|---|
| Name, title, company, city, skills, tags | The number of cards, verdicts and scores in old reports |
| Card text and AI reason in every screening | The candidate and CV in the ATS, if there is one. The link from that CV to its search string also stays |
| Card text and reason of your Open / Skip decisions | Your verdict itself, without the person. The AI no longer learns from it |
| Their lines in saved AI instructions | The other lines |
| Notes in SA's checks and CV lists | The counts of those checks. A wrong Skip still waiting for your answer is removed |

- Old backup files keep the data until those files are deleted.
- Memory notes and rules written by hand are not searched.
- Seen again on Naukri, the person comes back as a new person. No fingerprint is kept.
- Another record or card with the same name but another employer stays, and the screen says so.
- While a screening is still being saved, deleting is refused for some minutes.

## AI for unclear functions
- Sent: title, company, key skills. Not sent: name, city, phone, email.
- 25 people per AI call, with the AI provider that ATS Settings uses.
- Nobody is sent twice, also when the AI had no answer. Only if the AI refused the call or did not reply can those people be asked again.
- The cost shown first is a high estimate. The amount spent comes from the AI cost meter.
- A tag set by an admin is never changed.

## Files
- New: `modules/sa_map_admin.py`, `test_sa_map_admin.py`, this note
- Changed: `modules/sa_map.py`, `modules/sa_check.py`, `modules/__init__.py`, `sa-map-ui.js`; one condition each in `modules/naukri_screen.py`, `modules/screen_feedback.py` and `modules/job_profile.py`, so that emptied decisions are not sent to the AI

`server.py`, the extension, scores and Matching Candidates did not change.

## Database
Two new tables: `sa_deleted` (number of the emptied record, who, when) and `sa_ai_asked` (who was already sent to the AI). Nothing is dropped or renamed.

## Deploy
Merge the pull request, wait for Render, reload the ATS with Ctrl+Shift+R.

## Check on screen
1. **Nearby functions:** press **Change** at Sales, tick Quality, **Show the effect**, then **Cancel**.
2. Press **Delete this person** on anyone, read the box, then **Cancel**.
3. **AI for unclear functions:** read number and cost, press **Yes, run**, then look at **Check tag**.

## Connector tools
No new tool and no new input. In `sa_search_map`, `function_from` can now also be `ai_check`, with `guess: true`: the AI's guess, not yet checked by the admin. The skills need no change.

## Roll back
Press **Back to the original list**, then revert the merge commit on GitHub. The new tables stay and are not used. Deleted people do not come back.

## Not done, not tested
- Not tested with the real AI or live data. The real cost is known after the first run.
- The database file does not get smaller by deleting a person.
