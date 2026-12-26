"""
Daily backup that really runs every day (Dec 2026)

server.daily_backup() was called only when the server started. Without a restart
no backup was made, for days or weeks. This worker calls the same function:
  * at night, 2 to 5 AM India time, when the newest copy is 6 hours old or older
  * at any other time when the newest copy is 24 hours old or older, or missing
What a backup is, how many are kept (BACKUP_KEEP, default 3) and the free-space
check stay in server.daily_backup(). A skipped or failed backup is tried again
at the next check. /admin/storage shows the last result.
"""

import datetime
import os
import sys
import threading
import time
from pathlib import Path

CHECK_SEC = 30 * 60
IST = datetime.timedelta(hours=5, minutes=30)
NIGHT, NIGHT_AGE_H, MAX_AGE_H = range(2, 5), 6, 24


def newest_age_hours(folder, now=None):
    """Age of the newest finished backup, or None when there is none."""
    times = []
    for p in Path(folder).glob('hirelab_*.db'):
        try:
            times.append(p.stat().st_mtime)
        except OSError:
            pass
    return ((now or time.time()) - max(times)) / 3600 if times else None


def due(age, now=None):
    if age is None or age >= MAX_AGE_H:
        return True
    hour = (datetime.datetime.fromtimestamp(now or time.time(), datetime.timezone.utc) + IST).hour
    return hour in NIGHT and age >= NIGHT_AGE_H


def tick(now=None):
    """Make a backup if one is due. True when it was tried."""
    from modules.shared import _core
    core = _core()
    if not due(newest_age_hours(core.BAK_DIR, now), now):
        return False
    core.daily_backup()
    return True


def _loop():
    while True:
        time.sleep(CHECK_SEC)                # the server start makes its own backup
        try:
            tick()
        except Exception as e:
            print('[backup-schedule] %s: %s' % (type(e).__name__, e))


_started = False


def start_worker():
    global _started
    if _started or 'pytest' in sys.modules or os.environ.get('HIRELAB_NO_WORKERS'):
        return
    _started = True
    threading.Thread(target=_loop, daemon=True).start()
    print('[backup-schedule] daily backup worker started')


start_worker()
