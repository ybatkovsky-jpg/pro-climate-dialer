"""Reject tracked path and Studio module-name collisions before Windows checkout/build."""
from collections import defaultdict
from pathlib import Path, PurePosixPath
import subprocess
import sys

MODULE_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs"}


def find_collisions(paths):
    """Check all path components, plus extensionless Studio imports."""
    spellings = defaultdict(set)
    kinds = defaultdict(set)
    modules = defaultdict(set)
    for path in set(paths):
        parts = path.split("/")
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            folded = prefix.casefold()
            spellings[folded].add(prefix)
            kinds[folded].add("file" if i == len(parts) else "directory")
        p = PurePosixPath(path)
        # Different extensions can still resolve ambiguously on Windows, e.g.
        # Knowledge.tsx and knowledge.ts imported without their extensions.
        if path.casefold().startswith("frontend/voice-studio/") and p.suffix.casefold() in MODULE_SUFFIXES:
            modules[str(p.with_suffix("")).casefold()].add(path)
    errors = []
    for key in sorted(spellings):
        if len(spellings[key]) > 1 or len(kinds[key]) > 1:
            errors.append(("path", tuple(sorted(spellings[key]))))
    for key in sorted(modules):
        if len(modules[key]) > 1:
            errors.append(("module", tuple(sorted(modules[key]))))
    return errors


def main():
    root = Path(__file__).resolve().parents[1]
    raw = subprocess.check_output(["git", "ls-files", "-z", "--full-name"], cwd=root)
    paths = [p.decode("utf-8", "surrogateescape") for p in raw.split(b"\0") if p]
    errors = find_collisions(paths)
    if errors:
        for kind, names in errors:
            print(f"Case-insensitive {kind} collision: " + " / ".join(names), file=sys.stderr)
        return 1
    print(f"Checked {len(set(paths))} tracked paths: no case-insensitive path/module collisions.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
