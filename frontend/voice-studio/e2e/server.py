"""Disposable API fixture; only synthetic local data. Never touches configured DBs."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
from voice_studio.storage import StudioDB
from voice_studio.operator import password_hash

with tempfile.TemporaryDirectory(prefix="studio-f03-") as directory:
    root = Path(directory)
    env = dict(os.environ, STUDIO_GENERATION_PROVIDER='mock', STUDIO_ALLOW_EXTERNAL_GENERATION='0',
               STUDIO_DB_PATH=str(root / "studio.db"),
               DB_PATH=str(root / "unused-middleware.db"),
               STUDIO_STAGING_STATE_PATH=str(root / "unused-staging.db"),
               STATE=str(root / "unused-staging.db"))
    subprocess.run([sys.executable, "-m", "voice_studio.operator", "bootstrap-admin",
                    "--organization", "Учебная компания", "--login", "studio-owner"],
                   input="synthetic-f03-password\nsynthetic-f03-password\n",
                   text=True, capture_output=True, check=True, env=env)
    # Additional roles are synthetic fixture membership rows, not a public
    # provisioning API. All browser sessions are obtained via real login.
    store = StudioDB.from_env(env)
    with store.connection(write=True) as db:
        org = db.execute("SELECT id FROM organizations").fetchone()[0]
        owner = db.execute("SELECT id FROM users WHERE login='studio-owner'").fetchone()[0]
        other = str(uuid4())
        db.execute("INSERT INTO organizations VALUES(?,?)",(other,"Вторая учебная компания"))
        db.execute("INSERT INTO memberships VALUES(?,?,?,1)",(other,owner,"owner"))
        encoded = password_hash("synthetic-f03-password")
        # F12 publications live in an isolated organization, not the F07/F11 queue.
        experiment_org = str(uuid4())
        db.execute("INSERT INTO organizations VALUES(?,?)",(experiment_org,"Учебная компания F12"))
        for login, role in (("studio-experiment-owner","owner"),("studio-experiment-dictor","dictor"),
                            ("studio-experiment-manager","manager")):
            user = str(uuid4())
            db.execute("INSERT INTO users VALUES(?,?,?,1)",(user,login,encoded))
            db.execute("INSERT INTO memberships VALUES(?,?,?,1)",(experiment_org,user,role))
        # F13 has independent source runs and users; never pollute F07/F11/F12 fixtures.
        experience_org = str(uuid4())
        db.execute("INSERT INTO organizations VALUES(?,?)",(experience_org,"Учебная компания F13"))
        for login, role in (("studio-experience-owner","owner"),("studio-experience-dictor","dictor"),
                            ("studio-experience-manager","manager")):
            user = str(uuid4())
            db.execute("INSERT INTO users VALUES(?,?,?,1)",(user,login,encoded))
            db.execute("INSERT INTO memberships VALUES(?,?,?,1)",(experience_org,user,role))
        # F14 review fixtures must not affect earlier recording or experiment queues.
        proposal_org = str(uuid4())
        db.execute("INSERT INTO organizations VALUES(?,?)",(proposal_org,"Учебная компания F14"))
        for login, role in (("studio-proposal-owner","owner"),("studio-proposal-dictor","dictor"),
                            ("studio-proposal-manager","manager"),("studio-proposal-admin","admin")):
            user = str(uuid4())
            db.execute("INSERT INTO users VALUES(?,?,?,1)",(user,login,encoded))
            db.execute("INSERT INTO memberships VALUES(?,?,?,1)",(proposal_org,user,role))
        # F16 screen audit uses a fresh, empty synthetic organization.
        audit_org = str(uuid4())
        db.execute("INSERT INTO organizations VALUES(?,?)",(audit_org,"Учебная компания F16"))
        for login in ("studio-audit-desktop","studio-audit-mobile"):
            user = str(uuid4())
            db.execute("INSERT INTO users VALUES(?,?,?,1)",(user,login,encoded))
            db.execute("INSERT INTO memberships VALUES(?,?,?,1)",(audit_org,user,"owner"))
        # F15 fake CRM and financial fixtures have no shared queues with F03-F14.
        finance_org = str(uuid4())
        db.execute("INSERT INTO organizations VALUES(?,?)",(finance_org,"Учебная компания F15"))
        for login, role in (("studio-finance-owner","owner"),("studio-finance-manager","manager"),
                            ("studio-finance-dictor","dictor"),("studio-finance-admin","admin")):
            user = str(uuid4())
            db.execute("INSERT INTO users VALUES(?,?,?,1)",(user,login,encoded))
            db.execute("INSERT INTO memberships VALUES(?,?,?,1)",(finance_org,user,role))
        for login, role in (("studio-admin","admin"),("studio-manager","manager"),("studio-dictor","dictor"),
                            ("studio-expiry","owner"),("studio-network","owner"),
                            ("studio-visual","owner"),("studio-errors","owner"),
                            ("studio-editor","owner"),("studio-knowledge-manager","manager"),
                            ("studio-knowledge-owner","owner"),("studio-recording-owner","owner"),
                            ("studio-recording-dictor","dictor")):
            user = str(uuid4())
            db.execute("INSERT INTO users VALUES(?,?,?,1)",(user,login,encoded))
            db.execute("INSERT INTO memberships VALUES(?,?,?,1)",(org,user,role))
    # Only this disposable E2E child raises the shared loopback peer budget.
    # Per-login and mutation budgets remain unchanged. Production auth.py,
    # CLI defaults and deployed process configuration are not modified.
    launcher = """
from voice_studio import auth
from voice_studio.app import main
original_limit = auth._limit
def browser_peer_limit(conn, bucket, maximum, now, period):
    if bucket.startswith("peer:") and maximum == 30 and period == 300:
        maximum = 120
    return original_limit(conn, bucket, maximum, now, period)
auth._limit = browser_peer_limit
main()
"""
    subprocess.run([sys.executable, "-c", launcher], check=True, env=env)
