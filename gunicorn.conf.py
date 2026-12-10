# Gunicorn loads ./gunicorn.conf.py automatically. The start command's flags
# (bind, workers, threads, timeout) still decide every setting; this file only
# adds a start-up hook. Keep top-level names clear of gunicorn setting names.


def on_starting(server):
    """Runs once in the gunicorn master, before the port is opened and before
    the app is loaded. Used for the opt-in, one-time ElektraJobs migration
    (see boot_migrate.py); a no-op unless ELEKTRA_MIGRATE_ON_BOOT=1."""
    try:
        import os
        import sys
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import boot_migrate
        boot_migrate.run()
    except Exception as e:  # never stop the app from starting
        print(f'[boot-migrate] hook error: {e!r}', flush=True)
