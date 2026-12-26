# Clean up the old Gmail copy (step 2 of 2)

A page, **Email → ⋯ → Clean up old emails** (`/admin/email-cleanup`), that removes the old copy of Gmail from the ATS.
Deploying it deletes nothing. It works only when a company admin ticks both boxes and presses **Delete**.

## What goes and what stays
| Goes | Stays |
|---|---|
| Emails with nobody from your candidates, client contacts or client domains | Text of emails with candidates and clients, and of emails sent from the ATS |
| Emails already in the ATS trash | Conversations on candidate profiles, including those |
| Every attachment file | Attachment names, all candidate CVs, client files |
| The formatting (HTML) of the emails that stay | Drafts and the files attached to them |

It cleans one workspace at a time: the one you are logged in to. A file that two workspaces share is deleted only after both are cleaned.
Gmail is never touched.

## How to use it
1. Deploy the earlier pull request (Email Box removal) first, or together with this one.
2. Download the database from `/backup`. It does not contain the attachment files. If you need one, save it from Gmail first.
3. Open the page and read the numbers.
4. Look at **Is a client in this list?** These companies are not in your client contacts, so their emails would go. Companies
   you wrote to are at the top. Tick a client and press **Save and count again**. Its emails then stay, and the sync keeps new ones.
5. Tick both boxes and press **Delete**. Keep the page open until it says Done. If it stops, open the page again and continue.
6. Log in to the other workspace and repeat.
7. Last, press **Compact database** once (platform owner only). The ATS may pause for about a minute.
8. Check the disk at `/admin/storage`.

## Files
- New: `modules/mail_cleanup.py`, `test_mail_cleanup.py`, this note
- Changed: `modules/mail_light.py` (also keeps mail with people profiles were shared with, and the clients ticked on the page),
  `modules/__init__.py`, `modules/app_nav.py`, `index.html` (one menu entry)

No table or column is added, dropped or renamed. The ticked clients are one setting, `mail_keep_domains`.

## Roll back
Reverting the code removes the page. **Deleted emails and files do not come back**, except emails from the downloaded database.

## Checked
In a browser with 9,000 made-up emails and 3,000 files: 6,000 emails and all files were deleted in about 4 seconds, and the
database went from 289 MB to 14 MB. A live server is slower. It has not been run on live data.

## Later
The unused inbox routes and the old mirror code can be removed after both workspaces are clean.
