import sqlite3
from contextlib import closing

import pytest

from agent_harness.store import Store


def test_failed_team_index_rolls_back_the_schema_upgrade(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, created REAL,
                      messages TEXT, team_id TEXT, role_id TEXT)""")
        db.execute("""INSERT INTO sessions VALUES
                      ('a', 'First', 1, '[]', 'team', 'general'),
                      ('b', 'Second', 2, '[]', 'team', 'general')""")
        before = list(db.iterdump())

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        Store(path)

    with closing(sqlite3.connect(path)) as db:
        assert list(db.iterdump()) == before
