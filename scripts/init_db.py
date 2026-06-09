#!/usr/bin/env python3
"""
Initialize the database with schema and default data.

Usage: python scripts/init_db.py [--reset]
  --reset: Drop all tables and recreate from scratch
"""

import sys
import os

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from middleware.models import init_db
from middleware.database import def_code_repo


def main():
    reset = "--reset" in sys.argv

    if reset:
        print("⚠️  Resetting database...")
        db_path = os.environ.get("DB_PATH", os.path.join(
            os.path.dirname(os.path.dirname(__file__)), "db", "dialer.db"
        ))
        if os.path.exists(db_path):
            os.unlink(db_path)
            print(f"  Deleted: {db_path}")

    # Initialize schema
    init_db()
    print("✅ Database schema created")

    # Load default DEF codes
    def_code_repo.load_defaults()
    print("✅ Default DEF codes loaded")

    # Verify
    codes = def_code_repo.get_all()
    print(f"✅ {len(codes)} DEF codes in database")


if __name__ == "__main__":
    main()
