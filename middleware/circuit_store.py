"""Durable outbound circuit state for the single-worker middleware."""
import sqlite3
from contextlib import closing


class CircuitStore:
    def __init__(self, path):
        self.path = path

    def load(self):
        with closing(sqlite3.connect(self.path, timeout=1)) as conn, conn:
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
        with closing(sqlite3.connect(self.path, timeout=1)) as conn, conn:
            result = conn.execute("UPDATE outbound_circuit SET failures=?, paused_reason=? WHERE id=1", (failures, reason))
            if result.rowcount != 1:
                raise RuntimeError("missing outbound circuit state")
