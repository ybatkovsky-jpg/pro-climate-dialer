"""Disposable API fixture; only synthetic local data. Never touches configured DBs."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
os.chdir(ROOT)
with tempfile.TemporaryDirectory(prefix="studio-f03-") as directory:
    root = Path(directory)
    env = dict(os.environ, STUDIO_DB_PATH=str(root / "studio.db"),
               DB_PATH=str(root / "unused-middleware.db"),
               STUDIO_STAGING_STATE_PATH=str(root / "unused-staging.db"),
               STATE=str(root / "unused-staging.db"))
    subprocess.run([sys.executable, "-m", "voice_studio.operator", "bootstrap-admin",
                    "--organization", "Учебная компания", "--login", "studio-owner"],
                   input="synthetic-f03-password\nsynthetic-f03-password\n",
                   text=True, capture_output=True, check=True, env=env)
    subprocess.run([sys.executable, "-m", "voice_studio.app"], check=True, env=env)
