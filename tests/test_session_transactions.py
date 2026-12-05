import sqlite3
from contextlib import closing

import pytest

from samwise_companion.config import Settings
from samwise_companion.db import Database
from samwise_companion.security import bump_visits, get_session, new_session


def test_sw013_allocation_and_cap_eviction_rollback_together(tmp_path):
    settings = Settings(data_dir=tmp_path, session_max_active=16)
    with closing(Database(settings.db_path)) as db:
        for _ in range(settings.session_max_active):
            new_session(db, settings)
        db.execute("""CREATE TRIGGER qa_block_evict BEFORE DELETE ON sessions
                    BEGIN SELECT RAISE(ABORT, 'qa eviction fault'); END""")
        with pytest.raises(sqlite3.DatabaseError, match="qa eviction fault"):
            new_session(db, settings)
        assert db.table_count("sessions") == settings.session_max_active


def test_session_touch_returns_committed_row(tmp_path):
    settings = Settings(data_dir=tmp_path)
    with closing(Database(settings.db_path)) as db:
        session = new_session(db, settings)
        db.execute("UPDATE sessions SET last_seen_at='2001-01-01' WHERE id=?", (session.id,))
        live = get_session(db, settings, session.id)
        assert live.last_seen_at == db.scalar("SELECT last_seen_at FROM sessions WHERE id=?", (session.id,))
        assert bump_visits(db, session.id) == 1
        db.execute("DELETE FROM sessions WHERE id=?", (session.id,))
        assert get_session(db, settings, session.id) is None
        assert bump_visits(db, session.id) == 0
