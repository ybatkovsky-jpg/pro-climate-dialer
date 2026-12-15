"""Local operator bootstrap. Passwords never appear in arguments or logs."""
import argparse
import getpass
import hashlib
import hmac
import re
import secrets
from uuid import uuid4

from .storage import StudioDB

LOGIN = re.compile(r"[a-z0-9][a-z0-9_.-]{2,63}", re.ASCII)
# scrypt parameters fixed by version: 32 MiB memory, three passes.
N, R, P = 2**15, 8, 3


def password_hash(password):
    if not isinstance(password, str) or not 12 <= len(password) <= 128:
        raise ValueError("password length must be 12–128 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P,
                            maxmem=64*1024**2, dklen=32)
    return "scrypt-v1:" + salt.hex() + ":" + digest.hex()


def verify_password(password, encoded):
    if not isinstance(password, str) or not 12 <= len(password) <= 128:
        return False
    try:
        version, salt, expected = encoded.split(":")
        if version != "scrypt-v1" or len(salt) != 32 or len(expected) != 64:
            return False
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=N,
                                r=R, p=P, maxmem=64*1024**2, dklen=32)
        return hmac.compare_digest(digest, bytes.fromhex(expected))
    except (ValueError, TypeError, AttributeError):
        return False


def bootstrap(db, org_name, login, password):
    if not isinstance(org_name, str) or not 1 <= len(org_name.strip()) <= 200:
        raise ValueError("invalid organization name")
    if not isinstance(login, str) or not LOGIN.fullmatch(login):
        raise ValueError("invalid login")
    encoded = password_hash(password)
    org_id, user_id = str(uuid4()), str(uuid4())
    with db.connection(write=True) as conn:
        if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            raise RuntimeError("bootstrap already completed")
        conn.execute("INSERT INTO organizations VALUES(?,?)", (org_id, org_name.strip()))
        conn.execute("INSERT INTO users VALUES(?,?,?,1)", (user_id, login, encoded))
        conn.execute("INSERT INTO memberships VALUES(?,?,?,1)", (org_id, user_id, "owner"))
        conn.execute("""INSERT INTO audit_log
            VALUES(?,?,?,?,?,?,CAST(strftime('%s','now') AS INTEGER),?)""",
            (str(uuid4()), org_id, user_id, "bootstrap", user_id, "success", str(uuid4())))
    return org_id, user_id


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("initialize")
    b = sub.add_parser("bootstrap-admin")
    b.add_argument("--organization", required=True)
    b.add_argument("--login", required=True)
    args = parser.parse_args(argv)
    db = StudioDB.from_env()
    db.initialize()
    if args.command == "bootstrap-admin":
        password = getpass.getpass("Password: ")
        if password != getpass.getpass("Repeat password: "):
            parser.error("password mismatch")
        bootstrap(db, args.organization, args.login, password)
        print("Studio owner initialized.")
    else:
        print("Studio database initialized.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
