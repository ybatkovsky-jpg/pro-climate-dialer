#!/usr/bin/env python3
"""
Seed scenario YAML files if they don't exist.

Checks config/scenarios/ for required scenario files and
creates defaults if missing.

Usage: python scripts/seed_scenarios.py
"""

import os
import sys
import shutil

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SCENARIOS_SRC = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "config", "scenarios"
)
SCENARIOS_TARGET = os.environ.get("SCENARIOS_DIR", SCENARIOS_SRC)

REQUIRED_SCENARIOS = ["cold_call.yaml", "follow_up.yaml", "confirmation.yaml"]


def main():
    os.makedirs(SCENARIOS_TARGET, exist_ok=True)

    created = 0
    for filename in REQUIRED_SCENARIOS:
        target = os.path.join(SCENARIOS_TARGET, filename)
        if not os.path.exists(target):
            # Copy from source if available
            src = os.path.join(SCENARIOS_SRC, filename)
            if os.path.exists(src) and src != target:
                shutil.copy2(src, target)
                print(f"  Copied: {filename}")
            else:
                print(f"  ⚠️  Missing: {filename} — scenario will use built-in defaults")
            created += 1
        else:
            print(f"  ✅ Exists: {filename}")

    if created:
        print(f"\n✅ {created} scenario files processed")
    else:
        print("\n✅ All scenario files already exist")


if __name__ == "__main__":
    main()
