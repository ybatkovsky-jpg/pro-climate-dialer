"""Durable outbound circuit state for the single-worker middleware."""
import sqlite3
from core.private_storage import private_database
from contextlib import closing


RECORDING_HEALTH_SCHEMA = """
    CREATE TABLE IF NOT EXISTS recording_health (
        id INTEGER PRIMARY KEY CHECK(id=1),
        failures INTEGER NOT NULL CHECK(failures>=0),
        consecutive INTEGER NOT NULL CHECK(consecutive>=0 AND consecutive<=failures)
    )
"""


class CircuitStore:
    def __init__(self, path):
        self.path = path

    def load(self):
        with closing(sqlite3.connect(private_database(self.path, create=True), timeout=1)) as conn, conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS outbound_circuit (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    failures INTEGER NOT NULL CHECK(failures>=0),
                    paused_reason TEXT
                )
            """)
            conn.execute("INSERT OR IGNORE INTO outbound_circuit VALUES (1, 0, NULL)")
            row = conn.execute("SELECT failures, paused_reason FROM outbound_circuit WHERE id=1").fetchone()
            if row is None or type(row[0]) is not int or row[0] < 0:
                raise RuntimeError("invalid outbound circuit state")
            return row[0], row[1]

    def save(self, failures, reason):
        with closing(sqlite3.connect(private_database(self.path), timeout=1)) as conn, conn:
            result = conn.execute("UPDATE outbound_circuit SET failures=?, paused_reason=? WHERE id=1", (failures, reason))
            if result.rowcount != 1:
                raise RuntimeError("missing outbound circuit state")


    def load_recording(self):
        with closing(sqlite3.connect(private_database(self.path), timeout=1)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(RECORDING_HEALTH_SCHEMA)
            conn.execute("INSERT OR IGNORE INTO recording_health VALUES(1,0,0)")
            return conn.execute("SELECT failures,consecutive FROM recording_health WHERE id=1").fetchone()

    def record_recording(self, failed):
        """For direct queue use; normal call rows update counters atomically via trigger."""
        with closing(sqlite3.connect(private_database(self.path), timeout=1)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(RECORDING_HEALTH_SCHEMA)
            conn.execute("INSERT OR IGNORE INTO recording_health VALUES(1,0,0)")
            if failed:
                conn.execute("UPDATE recording_health SET failures=failures+1,consecutive=consecutive+1 WHERE id=1")
            else:
                conn.execute("UPDATE recording_health SET consecutive=0 WHERE id=1")
            return conn.execute("SELECT failures,consecutive FROM recording_health WHERE id=1").fetchone()
