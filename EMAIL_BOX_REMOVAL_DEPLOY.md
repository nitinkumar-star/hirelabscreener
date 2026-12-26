# Email Box removed (step 1 of 2)

The ATS no longer keeps a copy of Gmail. It still sends email, and it still shows mail with a
candidate or a client on that person's profile.

**This step deletes nothing.** Old mail and attachments stay on the disk until step 2 (a "Clean up"
button that first shows the numbers and works only when an admin presses it).

## What changes
| Area | Before | Now |
|---|---|---|
| Menu | "Email Box" with inbox, sent, archive, trash | "Email": write, drafts, campaigns, Email Agent |
| Mail read from Gmail | Every mail, with a download of the full history | Only mail with a candidate, a client contact or a client's own domain, people a campaign or BD mail went to, replies to mail sent from the ATS, and bounce notices |
| What is stored | Text, HTML and every attachment | Text only, plus the attachment NAMES |
| Files sent from the ATS | A copy kept for ever | Removed from the disk once the mail has gone out |
| Client page, Emails | Only mail logged by hand | Also mail exchanged with that client's contacts (admins) |
| Candidate page, Emails | Replies and mail sent from the ATS | Also mail an admin sent to them straight from Gmail, and file names |

Two consequences to know:
- A CV that a candidate attaches to a reply is not copied into the ATS. Open it in Gmail and upload it.
- Deleting, starring or reading a mail in the ATS is gone; do that in Gmail.

## Files
- New: `modules/mail_light.py` (what is kept), `test_mail_light.py`, this note
- Changed: `server.py` (sync, sending, two profile routes), `index.html` (Email page), `modules/mail_sync.py`
  (one new index), `modules/app_nav.py`, `mcp_server.py` (one example), `academy_content.py`, `test_app_nav.py`, `test_mail_mirror.py`
- Removed: `test_email_wave0.py` (it tested the layout of the removed inbox)

Database: one new index, `idx_emails_people`. No table or column is dropped or changed. The index is built at the
first start, which can take a little longer than usual.

The old inbox routes and `mail_mirror`, `mail_power`, `mail_diag` stay in the code until the clean-up has been
run, so rolling back is simple. No screen uses the inbox routes, except the drafts list.

## Deploy
1. Merge the pull request. If Render does not deploy by itself, press **Manual Deploy**.
2. Reload the ATS with Ctrl+Shift+R.

## Check on screen
1. The menu says **Email**, and the page opens on **Write** with your drafts.
2. Send yourself a mail with a file attached. It must arrive with the file.
3. From another address saved on a test candidate, reply to it. Within about 5 minutes the reply is on that candidate's profile.
4. Open a client that has contacts with email addresses, then **Emails**: recent mail with them is listed.
5. Campaigns and Email Agent open and show what they showed before.

## Roll back
Revert the merge commit and deploy. The old inbox returns with all old mail. Unrelated mail that arrived in
between is fetched again only if it is from the last 30 days (older mail: from the history download).
Attachment files of mail that arrived in between stay in Gmail only.

## Not tested
A real Gmail account. The tests use a made-up mail server.
