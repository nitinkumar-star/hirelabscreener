"""Run the one-time ElektraJobs migration before the web server starts.

Called from gunicorn.conf.py (``on_starting``): gunicorn has not opened the
port, forked its worker or loaded the app yet, so nothing else is using the
database. On Render a service with a persistent disk stops the old instance
before the new one boots, so this is the one moment the migration has the
database to itself (the live app's readers otherwise keep it from flushing).

Does nothing unless ELEKTRA_MIGRATE_ON_BOOT=1. Never stops the app from
starting: any problem is logged and gunicorn carries on as usual.
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def enabled():
    return os.environ.get('ELEKTRA_MIGRATE_ON_BOOT', '').strip().lower() in (
        '1', 'true', 'yes', 'on')


def run():
    """Run the migration in a child process; return its exit code, or None
    when it is switched off or could not be started."""
    if not enabled():
        return None
    try:
        timeout = int(os.environ.get('ELEKTRA_BOOT_TIMEOUT', '') or 780)
    except ValueError:
        timeout = 780
    env = dict(os.environ, HIRELAB_NO_WORKERS='1', PYTHONUNBUFFERED='1')
    cmd = [sys.executable, os.path.join(HERE, 'migrate_elektrajobs.py'), '--boot']
    print('[boot-migrate] ElektraJobs migration: starting before the web server',
          flush=True)
    try:
        r = subprocess.run(cmd, cwd=HERE, env=env, timeout=timeout)
    except Exception as e:  # timeout, missing file, …
        print(f'[boot-migrate] did not complete: {e!r} — the app starts as usual',
              flush=True)
        return None
    print(f'[boot-migrate] finished (exit code {r.returncode})', flush=True)
    return r.returncode


if __name__ == '__main__':
    run()
