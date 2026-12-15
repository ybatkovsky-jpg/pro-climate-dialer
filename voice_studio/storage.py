"""Isolated Studio database and checked forward migrations.

No middleware imports. Windows is for offline tests only; POSIX private storage
is required for real deployment. Trusted private parent is the security boundary.
"""
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from core.private_storage import checked_path, private_parent, private_fd, private_database

BASE_SCHEMA = (
    "CREATE TABLE organizations (id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL)",
    """CREATE TABLE users (id TEXT PRIMARY KEY NOT NULL, login TEXT NOT NULL UNIQUE,
       password_hash TEXT NOT NULL, enabled INTEGER NOT NULL CHECK(enabled IN (0,1)))""",
    """CREATE TABLE memberships (org_id TEXT NOT NULL REFERENCES organizations(id),
       user_id TEXT NOT NULL REFERENCES users(id), role TEXT NOT NULL
       CHECK(role IN ('owner','admin','manager','dictor')), enabled INTEGER NOT NULL
       CHECK(enabled IN (0,1)), PRIMARY KEY(org_id,user_id))""",
    """CREATE TABLE audit_log (id TEXT PRIMARY KEY NOT NULL, org_id TEXT REFERENCES organizations(id),
       actor_id TEXT REFERENCES users(id), action TEXT NOT NULL, entity_id TEXT,
       outcome TEXT NOT NULL, occurred_at INTEGER NOT NULL, request_id TEXT NOT NULL)""",
)
AUTH_SCHEMA = (
    """CREATE TABLE sessions (token_hash TEXT PRIMARY KEY NOT NULL,
       user_id TEXT NOT NULL REFERENCES users(id), csrf_hash TEXT NOT NULL,
       created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
       revoked_at INTEGER, CHECK(expires_at > created_at))""",
    "CREATE INDEX sessions_user_idx ON sessions(user_id)",
    """CREATE TABLE rate_limits (bucket TEXT PRIMARY KEY NOT NULL,
       window_start INTEGER NOT NULL, attempts INTEGER NOT NULL CHECK(attempts > 0))""",
)
MIGRATIONS = (BASE_SCHEMA, AUTH_SCHEMA)
LEDGER = """CREATE TABLE studio_migrations (version INTEGER PRIMARY KEY,
    checksum TEXT NOT NULL, applied_at TEXT NOT NULL)"""
SIDECARS = ("", "-wal", "-shm", "-journal")


def migration_checksum(statements):
    return sha256("\n".join(statements).encode("utf-8")).hexdigest()


def _paths(path):
    return [checked_path(str(path) + suffix) for suffix in SIDECARS]


def _identity(path):
    try:
        info = path.stat()
        return info.st_dev, info.st_ino
    except FileNotFoundError:
        return None


def _assert_disjoint(path, protected):
    candidates = _paths(path)
    for other in protected:
        for a in candidates:
            for b in _paths(other):
                ai, bi = _identity(a), _identity(b)
                if (os.path.normcase(str(a)) == os.path.normcase(str(b))
                        or (ai is not None and ai == bi)):
                    raise PermissionError("studio and telephony state paths overlap")


def configured_paths(env=None):
    env = os.environ if env is None else env
    studio = env.get("STUDIO_DB_PATH")
    staging = env.get("STUDIO_STAGING_STATE_PATH") or env.get("STATE")
    middleware = env.get("DB_PATH") or str(Path(__file__).resolve().parents[1] / "db" / "dialer.db")
    if not studio or not staging:
        raise ValueError("STUDIO_DB_PATH and STUDIO_STAGING_STATE_PATH (or STATE) required")
    if not all(Path(p).is_absolute() for p in (studio, staging, middleware)):
        raise ValueError("absolute state paths required")
    # Include STATE even if the Studio-specific setting is present.
    protected = [middleware, staging]
    if env.get("STATE"):
        protected.append(env["STATE"])
    return studio, tuple(protected)


def _objects(db):
    return tuple(db.execute("""SELECT type,name,tbl_name,sql FROM sqlite_master
        WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name""").fetchall())


def _expected_schema(migrations, count, ledger=True):
    with closing(sqlite3.connect(":memory:")) as db:
        if ledger:
            db.execute(LEDGER)
        for statements in migrations[:count]:
            for sql in statements:
                db.execute(sql)
        return _objects(db)


class StudioDB:
    def __init__(self, path, *, protected, migrations=None):
        self.path = checked_path(path)
        self.protected = tuple(checked_path(p) for p in protected)
        if not self.protected:
            raise ValueError("protected telephony paths required")
        self.migrations = MIGRATIONS if migrations is None else tuple(migrations)
        if not self.migrations or any(not item for item in self.migrations):
            raise ValueError("empty migration set")
        _assert_disjoint(self.path, self.protected)

    @classmethod
    def from_env(cls, env=None):
        path, protected = configured_paths(env)
        return cls(path, protected=protected)

    def _checked(self, *, create=False):
        _assert_disjoint(self.path, self.protected)
        path = private_parent(self.path, create=create)
        if create:
            try:
                os.close(private_fd(path, os.O_CREAT | os.O_EXCL | os.O_RDWR))
            except FileExistsError:
                pass
        path = private_database(path)
        _assert_disjoint(path, self.protected)
        return path

    def _open(self):
        path = self._checked()
        db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5,
                             isolation_level=None)
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            if db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
                raise RuntimeError("foreign keys unavailable")
            if db.execute("PRAGMA synchronous").fetchone()[0] != 2:
                raise RuntimeError("FULL durability unavailable")
            self._checked()
            return db
        except BaseException:
            db.close()
            raise

    def _validate(self, db):
        objects = _objects(db)
        if not objects:
            if db.execute("PRAGMA user_version").fetchone()[0] != 0:
                raise RuntimeError("unknown empty schema")
            return 0
        if not any(item[1] == "studio_migrations" for item in objects):
            raise RuntimeError("unknown studio schema")
        rows = db.execute("SELECT version,checksum FROM studio_migrations ORDER BY version").fetchall()
        expected = [(i+1, migration_checksum(m)) for i,m in enumerate(self.migrations)]
        if len(rows) > len(expected) or rows != expected[:len(rows)]:
            raise RuntimeError("unknown or modified studio migration")
        if not rows or objects != _expected_schema(self.migrations, len(rows)):
            raise RuntimeError("partial or modified studio schema")
        if db.execute("PRAGMA user_version").fetchone()[0] != len(rows):
            raise RuntimeError("schema version mismatch")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise RuntimeError("database integrity failed")
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise RuntimeError("database foreign key violation")
        return len(rows)

    def _backup(self, version):
        # Caller holds BEGIN IMMEDIATE on a separate connection, preventing
        # concurrent writers while this read connection snapshots committed data.
        path = self.path.with_name(self.path.name + f".v{version}.{uuid4().hex}.backup")
        _assert_disjoint(path, self.protected)
        os.close(private_fd(path, os.O_CREAT | os.O_EXCL | os.O_RDWR))
        try:
            with closing(self._open()) as source, closing(sqlite3.connect(path)) as dest:
                source.backup(dest)
                if self._validate(dest) != version:
                    raise RuntimeError("backup verification failed")
            private_database(path)
            with os.fdopen(private_fd(path, os.O_RDONLY), "rb") as file:
                os.fsync(file.fileno())
            if os.name == "posix":
                fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            return path
        except BaseException:
            # Keep a failed private backup for operator investigation; never
            # report it as verified and never start the migration.
            raise

    def initialize(self):
        self._checked(create=True)
        with closing(self._open()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                count = self._validate(db)
                if count < len(self.migrations):
                    if count:
                        self._backup(count)
                    else:
                        db.execute(LEDGER)
                    for index, statements in enumerate(self.migrations[count:], count + 1):
                        for sql in statements:
                            db.execute(sql)
                        db.execute("INSERT INTO studio_migrations VALUES(?,?,?)",
                                   (index, migration_checksum(statements),
                                    datetime.now(timezone.utc).isoformat()))
                        db.execute(f"PRAGMA user_version={index}")
                    if self._validate(db) != len(self.migrations):
                        raise RuntimeError("migration did not reach target")
                db.commit()
            except BaseException:
                db.rollback()
                raise
            if db.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
                raise RuntimeError("WAL unavailable")
        self._checked()

    @contextmanager
    def connection(self, *, write=False):
        with closing(self._open()) as db:
            if db.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                raise RuntimeError("studio database is not initialized in WAL mode")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                if self._validate(db) != len(self.migrations):
                    raise RuntimeError("studio migration required")
                db.row_factory = sqlite3.Row
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise
