#!/usr/bin/env python3
"""
Load DEF codes into the database.

Supports two modes:
  1. Default: Load hardcoded ДФО region codes
  2. File: Load from CSV file (format: def_code,operator,region)

Usage:
  python scripts/load_def_codes.py
  python scripts/load_def_codes.py --file def_codes.csv
"""

import csv
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from middleware.models import init_db
from middleware.database import def_code_repo, DEFCodeRepository
from middleware.models import DEFCode


def load_defaults():
    """Load default DEF codes for ДФО region."""
    def_code_repo.load_defaults()
    codes = def_code_repo.get_all()
    print(f"✅ Loaded {len(codes)} default DEF codes")


def load_from_file(filepath: str):
    """Load DEF codes from a CSV file."""
    count = 0
    repo = DEFCodeRepository()

    with open(filepath, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            def_code = row.get("def_code", "").strip()
            operator = row.get("operator", "").strip()
            region = row.get("region", "").strip()

            if not def_code:
                continue

            # Determine route based on operator
            route = "max" if operator.upper() in ("МТС", "MTS") else "telegram"

            code = DEFCode(
                def_code=def_code,
                operator=operator,
                region=region,
                route=route,
            )
            repo.upsert(code)
            count += 1

    print(f"✅ Loaded {count} DEF codes from {filepath}")


def main():
    init_db()

    if "--file" in sys.argv:
        idx = sys.argv.index("--file")
        if idx + 1 < len(sys.argv):
            filepath = sys.argv[idx + 1]
            load_from_file(filepath)
        else:
            print("Error: --file requires a path argument")
            sys.exit(1)
    else:
        load_defaults()


if __name__ == "__main__":
    main()
