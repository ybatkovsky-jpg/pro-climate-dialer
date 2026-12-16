"""F16 offline heuristic Git scan. Reports locations/categories, never values.

This is candidate discovery, not proof of absence. No network calls, no
working-tree secrets, no credential validation, no automatic allowlisting.
Run from the repository root; --history adds every fetched ref's blobs.
"""
import argparse
import json
import re
import subprocess
from collections import Counter
from pathlib import Path

MAX_BYTES = 4 * 1024 * 1024
PATTERNS = {
    "private_key": re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"),
    "provider_token": re.compile(
        r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|"
        r"sk-(?:proj-)?[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{35})\b"),
    "jwt": re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    "credential_literal": re.compile(
        r"""(?i)\b(?:[a-z0-9_]*(?:password|passwd|secret|api_key|access_token|refresh_token|auth_token))[\"']?\s*[:=]\s*["']([^"'\r\n]{4,})["']"""),
    "env_credential": re.compile(
        r"(?i)^\s*[A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|API_KEY|ACCESS_TOKEN|REFRESH_TOKEN)\s*=\s*([^\s#]{4,})"),
    "email": re.compile(r"(?i)(?<![\w.+-])[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}\b"),
    "phone": re.compile(r"(?<![\w+])\+[1-9](?:[ ()-]?\d){7,14}(?!\d)"),
    "phone_ru_bare": re.compile(r"(?<![\w+\d])[78]\d{10}(?!\d)"),
}
# Explicitly recognizable synthetic examples are counted separately.
# Other matches, including test fixtures, need human review.
FIXTURE = re.compile(r"(?i)^(?:synthetic[-_]|dummy[-_]|fake[-_]|placeholder|replace[_ -]me|your[_ -]|\$\{|\{)")
SAFE_EMAIL = re.compile(r"(?i)@(?:example\.(?:com|org|net|invalid)|[a-z0-9.-]+\.invalid|users\.noreply\.github\.com)$")


def git(*args):
    return subprocess.check_output(["git", *args])


def tracked():
    rows = []
    for entry in git("ls-tree", "-r", "-z", "--full-tree", "HEAD").split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, kind, oid = meta.decode("ascii").split()
        if kind == "blob":
            rows.append((oid, name.decode("utf-8", "replace"), mode))
    return rows


def sensitive_path(path):
    name = Path(path).name.lower()
    return (name == ".env" or (name.startswith(".env.") and name != ".env.example")
            or name in {"b24_tokens.json", "id_rsa", "id_ed25519"}
            or ".bak." in name or name.endswith((".bak", ".backup", ".pem", ".key", ".pfx", ".p12", ".db", ".sqlite", ".sqlite3",
                              ".db-wal", ".db-shm", ".sqlite-wal", ".sqlite-shm"))
            or "private" in Path(path).parts)


def inspect_text(raw):
    if b"\0" in raw:
        return None
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    hits = []
    for number, line in enumerate(text.splitlines(), 1):
        for kind, pattern in PATTERNS.items():
            for match in pattern.finditer(line):
                value = match.group(1) if match.lastindex else match.group()
                fixture = ((kind in {"credential_literal", "env_credential"} and FIXTURE.match(value))
                           or (kind == "email" and SAFE_EMAIL.search(value)))
                hits.append((number, kind, "fixture_candidate" if fixture else "review"))
    return hits


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", action="store_true")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    current = tracked()
    by_oid = {}
    for oid, path, mode in current:
        by_oid.setdefault(oid, []).append(("HEAD", path, mode))
    if args.history:
        for line in git("rev-list", "--objects", "--all").decode("utf-8", "replace").splitlines():
            oid, sep, path = line.partition(" ")
            if sep and oid not in by_oid:
                by_oid[oid] = [("history", path, "")]
    findings, omitted = [], Counter()
    scanned = 0
    with subprocess.Popen(["git", "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        for oid, locations in sorted(by_oid.items()):
            # Report tracked sensitive filenames even when binary or too large.
            for scope, path, mode in locations:
                if scope == "HEAD" and (sensitive_path(path) or mode == "120000"):
                    findings.append({"scope":scope,"path":path,"line":0,"kind":"sensitive_path_or_symlink",
                                     "classification":"review","blob":oid})
            proc.stdin.write((oid + "\n").encode("ascii"))
            proc.stdin.flush()
            header = proc.stdout.readline().decode("ascii").split()
            if len(header) != 3:
                raise RuntimeError("Git object unavailable")
            _, kind, length = header
            length = int(length)
            if kind != "blob" or length > MAX_BYTES:
                remaining = length
                while remaining:
                    chunk = proc.stdout.read(min(remaining, 65536))
                    if not chunk:
                        raise RuntimeError("truncated Git object")
                    remaining -= len(chunk)
                omitted["non_blob" if kind != "blob" else "oversize_blob"] += 1
                hits = None
            else:
                raw = proc.stdout.read(length)
                if len(raw) != length:
                    raise RuntimeError("truncated Git blob")
                hits = inspect_text(raw)
                if hits is None:
                    omitted["binary_or_non_utf8_blob"] += 1
                else:
                    scanned += 1
            if proc.stdout.read(1) != b"\n":
                raise RuntimeError("invalid Git object framing")
            if hits is not None:
                for scope, path, _ in locations:
                    for number, category, classification in hits:
                        findings.append({"scope":scope,"path":path,"line":number,"kind":category,
                                         "classification":classification,"blob":oid})
        proc.stdin.close()
        if proc.wait() != 0:
            raise RuntimeError("Git scan failed")
    report = {
        "commit":git("rev-parse","HEAD").decode().strip(),
        "history_requested":args.history,
        "shallow":git("rev-parse","--is-shallow-repository").decode().strip()=="true",
        "tracked_paths":len(current),"text_blobs_scanned":scanned,
        "omitted_objects":dict(omitted),
        "counts":dict(Counter(f["classification"] for f in findings)),
        "findings":findings,
        "limitations":["heuristic patterns, not a credential validation or comprehensive PII detector",
                       "binary/non-UTF8/oversize blobs not content-scanned",
                       "history limited to fetched refs; paths are Git's representative names",
                       "fixture candidates still require human review"],
    }
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(report,ensure_ascii=True,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({k:v for k,v in report.items() if k!="findings"},ensure_ascii=True))


if __name__ == "__main__":
    main()
