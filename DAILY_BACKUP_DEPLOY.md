# Daily backup, every day

**Problem:** the "daily" backup was made only when the server started. Without a restart there was none.

**Now:** the ATS checks every 30 minutes and makes a backup at night (2 to 5 AM India time). If the newest copy is older than 24 hours, it makes one at once. A backup that was skipped, for example because the disk was full, is tried again at the next check.

**Not changed:** the 3 newest copies are kept on the server disk, and a backup is skipped when too little space would be left. A restart still makes one too.

**During a backup** the database can be read. Saving may wait some seconds, which is why it runs at night.

## Files
New: `modules/backup_schedule.py`, `test_backup_schedule.py`, this note. Changed: `modules/__init__.py` (one line). No database change.

## Deploy
Merge the pull request. The restart makes a backup at once.

## Check on screen
Open `/admin/storage`: "Last backup run" says OK with today's date. Look again the next morning.

## Roll back
Revert the merge commit.

## Keep in mind
These copies are on the same disk as the ATS. Also download a copy from `/backup` now and then, for example every week. CV files are not in the server copies.
