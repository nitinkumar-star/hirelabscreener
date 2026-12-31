# Settings: Features (install / uninstall)

- **Settings, Features** lists 23 parts of the ATS. Each user installs or uninstalls them for themselves; only their own menu changes.
- A company admin can also turn a feature off for everyone. Its screen then says it is off, and nobody can install it until the admin turns it on.
- Home, Mandates, Tasks, Talent, Settings and Admin Panel always stay. "Joining calls" shows by itself to the person who has such calls.
- No data is deleted and no background work stops (mail sync, reminders, the Claude connector).
- Installing never gives access. What a user sees is still decided by `modules/access.py`: a recruiter sees their own jobs and candidates, and the Central Database.
- Fixed on the way: recruiters saw Re-engage, Talent Pool, Market Pulse, Hot List and Team Activity in the menu, although only admins can open them.

New: `modules/features.py`, `features-ui.js`, table `feature_choices` (made at the start; no existing table changes). Everything is installed at first.

A new menu item must be added to `FEATURES` or `CORE` in `modules/features.py`; `test_features.py` fails otherwise.

Roll back: revert the pull request. The unused table does no harm.
