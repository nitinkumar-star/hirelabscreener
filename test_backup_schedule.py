"""
The daily backup runs without a server restart (modules/backup_schedule.py).
Run:   pytest test_backup_schedule.py -q
"""
import datetime
import os
import sqlite3

import pytest

from test_ra_search import srv  # noqa: F401 (fixture)
from modules import backup_schedule as b


def at(day, hour, minute=0):
    """A moment in India time."""
    ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    return datetime.datetime(2026, 12, day, hour, minute, tzinfo=ist).timestamp()


@pytest.fixture
def box(srv, tmp_path, monkeypatch):
    db, bak = tmp_path / 'live.db', tmp_path / 'backups'
    bak.mkdir()
    c = sqlite3.connect(db)
    c.execute('CREATE TABLE users (id INTEGER, name TEXT)'); c.execute("INSERT INTO users VALUES (1,'Demo')")
    c.commit(); c.close()
    monkeypatch.setattr(srv, 'DB_PATH', str(db)); monkeypatch.setattr(srv, 'BAK_DIR', str(bak))
    monkeypatch.setattr(srv, '_BACKUP_STATUS', {})
    return srv, db, bak


def test_when_it_is_due():
    assert b.due(None)
    assert b.due(24, at(27, 15)) and not b.due(23, at(27, 15))
    assert b.due(6, at(27, 2)) and b.due(20, at(27, 4, 59)) and not b.due(5, at(27, 3))
    assert not b.due(20, at(27, 1, 59)) and not b.due(20, at(27, 5))


def test_makes_a_real_copy_and_then_waits(box):
    srv, db, bak = box
    assert b.tick() and srv._BACKUP_STATUS['last'].startswith('OK')
    (f,) = bak.iterdir()
    c = sqlite3.connect(f)
    assert c.execute('SELECT name FROM users').fetchall() == [('Demo',)] and c.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
    c.close()
    assert not b.tick(os.path.getmtime(f) + 60)


def test_an_old_copy_does_not_count(box):
    srv, db, bak = box
    for d in (8, 9, 10, 11):
        p = bak / ('hirelab_2026-12-%02d.db' % d); p.write_bytes(db.read_bytes()); os.utime(p, (at(d, 10),) * 2)
    assert b.tick()
    names = sorted(p.name for p in bak.iterdir())
    assert len(names) == 3 and names[:2] == ['hirelab_2026-12-10.db', 'hirelab_2026-12-11.db']   # keeps 3


def test_too_little_space_is_tried_again(box, monkeypatch):
    srv, db, bak = box
    real = srv.shutil.disk_usage
    monkeypatch.setattr(srv.shutil, 'disk_usage', lambda p: type(real(p))(6 * 2**30, 6 * 2**30, 0))
    assert b.tick() and srv._BACKUP_STATUS['last'].startswith('SKIPPED') and list(bak.iterdir()) == []
    monkeypatch.setattr(srv.shutil, 'disk_usage', real)
    assert b.tick() and len(list(bak.iterdir())) == 1
