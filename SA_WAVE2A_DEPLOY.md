# Screening Agent (SA), Wave 2A: tags and the Naukri Talent Map

Every person seen in a Naukri screening gets a function and a product tag. Months later "business development, LV, Pune" finds them without a new Naukri search.

Screen: sidebar, **Naukri Talent Map**. Company admins only.

## How a tag is made
- **Function:** from the current title. Production and quality are separate, and so are business development and marketing. A title such as "Deputy Manager" stays "not clear" unless the AI helps.
- **Product:** from the title and key skills, then the AI (when ON), then the rest of the card without the earlier job, else "not shown".
- **Check tag:** the title and the AI disagree. The title wins until you decide.
- **Your correction** is never overwritten by a later screening. The old tag, who and when are kept.
- A card without a current job is tagged from the last job shown, and says so.

## Who is in the map
People whose function is the job's function or near it (the list of Matching Candidates), for every product. Others stay only in the search history and enter when a matching job sees them later. A job whose title does not say its function is named on the screen: its people cannot enter through it.

## AI tags are OFF after the deploy
The AI can name the tags in the same answer as the verdict, without an extra call. The answer and the instructions get a little longer.
**Compare on made-up cards** screens 20 made-up cards three times: as now, as now again, and with tags. The second run shows how much the AI moves by itself. Switch ON only when the change with tags is no bigger than that. This makes 12 small AI calls.

## Files
- New: `modules/sa_map.py`, `sa-map-ui.js`, `test_sa_map.py`, this note
- Changed: `modules/naukri_screen.py`, `modules/screen_runs.py`, `modules/ra_people.py`, `modules/sa_check.py`, `modules/tenant_guard.py`, `modules/__init__.py`, `index.html`, `mcp_server.py`, `test_sa_check.py`

The extension, `server.py` and Matching Candidates did not change.

## Database
Four new tables: `sa_tags`, `sa_tag_runs`, `sa_tag_log`, `sa_settings`. Nothing is dropped or renamed.

## Deploy
Merge the pull request, wait for Render, reload the ATS with Ctrl+Shift+R. Saved cards are tagged by a background loop, by code only, a few screenings at a time. The screen says how many are left. Start a new chat in Claude so that the new tools load.

## Check on screen
1. Open **Naukri Talent Map**. The line "still to be tagged" disappears after some minutes.
2. Filter Function = Business development, Product = LV switchgear and panels.
3. **Function not clear:** press **Change tag** on one person and save.
4. Bottom of the page, **AI tags in new screenings:** press **Compare on made-up cards**, read the result, then decide.

## Connector tools (version 1.14.0, company admins only)
| Tool | Input | Output |
|---|---|---|
| `sa_search_map` | `function`, `product`, `company`, `city`, `exp_min`, `exp_max`, `seen_since`, `text`, `show` (map, check, unclear), `offset`; all optional | `total`, `people` (25), `by_company`, `by_city`, `counts`, `next_offset` |
| `sa_suggest_tag` | `person_id`, `reason`, `function`, `products` | `suggestion_id`, `now`, `suggested`; the admin answers on the screen |

`sa_check_list` now also gives `person_id` and `tag` for each card.

Examples (made-up):
```json
{"tool": "sa_search_map", "arguments": {"function": "bd", "product": "lv", "city": "Pune"}}
{"tool": "sa_suggest_tag", "arguments": {"person_id": 812, "function": "sales", "reason": "Card says channel sales of MCB to dealers"}}
```
Functions: sales, bd, marketing, product, presales, service, production, quality, procurement, design, rnd, projects, maintenance, training, digital, it, data, analyst, hr, finance.
Products: lv, mv, hv, power, cables, lighting, bms, automation, solar, ups, datacenter, ev. Search also takes `none` (not shown).

For the `screening-agent` skill: check `tag` on the cards of `sa_check_list`, and use `sa_suggest_tag` for a wrong one. For the `research-agent` skill: use `sa_search_map` before a new Naukri search. The nearby functions of sales are business development, marketing, application / tendering and product management.

## Correction after 2A: card reading (same day)
Live data showed 1,471 of 3,460 people as "not clear". Three reading faults are corrected. No AI is used.
- **Key skills:** Naukri writes each skill on its own line and only the first was kept. Up to 25 are kept now (each ends with a bar on the real card, which the first version of this correction did not read). The Research Pack reads the same saved skills, so its counts can go up a little. Preferred locations are read the same way.
- **City:** the page label "Verified phone & email" is no longer taken as a city.
- **Titles:** bid / offer / category manager, testing, reliability, and titles that Naukri cut ("Strategic Mark...") are recognised, in the talent map only. Matching Candidates uses its own list, which is unchanged.
- **A guess from the key skills:** when the title says nothing, two or more skills of one function give a guess. It is always under **Check tag**: press **The guess is right** or **Change tag**. Until then it counts as that function in the map.

Saved screenings are tagged again by themselves after the deploy (about 5 minutes for 413 screenings). Tags set by an admin stay. Scores and verdicts do not change.

Tool output: a guessed tag has `guess: true` and `function_from: "skills"`. No new tool.

Roll back: revert the merge commit. The fuller skills stay in the saved people, which is harmless.

## Roll back
Switch AI tags OFF, then revert the merge commit on GitHub. The new tables stay and are not used.

## Not done, not tested
- Not tested with the real AI, live data or the real Claude connector. The comparison button is the test with the real AI.
- Wave 2B: changing the nearby list on screen, deleting a person from the map, and AI for old unclear cards with its number and cost first.
