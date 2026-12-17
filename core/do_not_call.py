"""Persistent staging do-not-call list using a small private JSON file."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


def normalize_number(phone: str) -> str:
    digits = "".join(ch for ch in str(phone) if ch.isdigit())
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    if not digits:
        raise ValueError("do-not-call number must contain digits")
    return digits


def load_numbers(path: Path) -> set[str]:
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return set()
    try:
        data = json.loads(raw)
    except ValueError:
        raise ValueError("do-not-call file is not valid JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("numbers"), list):
        raise ValueError("do-not-call file must contain a numbers list")
    return {
        normalize_number(value)
        for value in data["numbers"]
        if isinstance(value, str)
    }


def is_blocked(path: Path, phone: str) -> bool:
    return normalize_number(phone) in load_numbers(path)


def add_number(path: Path, phone: str) -> bool:
    digits = normalize_number(phone)
    numbers = load_numbers(path)
    if digits in numbers:
        return False
    numbers.add(digits)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=target.name + ".", suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"numbers": sorted(numbers)}, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temp_name, target)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return True
