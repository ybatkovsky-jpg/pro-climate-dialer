# F02 — isolated Studio foundation: operator and acceptance notes

Status: implementation of F02a/b/c submitted for owner acceptance; F03 not started.
Branch: dev/voice-scenario-studio, based on accepted F01 9398a42999ed5be7166f2c47af4a142f4b42d6ff.
This is an offline foundation, not a production or telephony release.

## Evidence

- First branch commit a22245c, CI 49543334247: all four mandatory jobs success.
- F02a: 0919b57, CI 49543901826: 649 collected, 489 integration/e2e passed, 160 unit passed on Linux. Owner found Windows fsync failure in two new migration tests.
- 6b5773e: writable private file descriptor for backup fsync. 71242d6: discover all test_f*.py recursively and run in both Windows jobs on this branch. CI 49545054392 success; both Windows F steps successful (28 tests); independently confirmed by owner. F02a accepted.
- F02b: 574d38e; CI 49544387853 success, before Windows discovery correction. Do not interpret that run as Windows F evidence.
- F02c: 464b42118c8be23ab2f1e2b91df9690f6bc13d3e; CI 49545456093 success. Actual job logs: 681 collected, 521 integration/e2e passed (21 warnings), 160 unit passed; 50 F tests passed in each Windows job. Four mandatory jobs success, d06-long intentionally skipped. Historical 631 baseline retained.
- Self-review follow-up: 9586ec6 verifies canonical version content, identity, utterance projection and approval evidence on replay; current draft digest checked on approval. 01d901531a870fc125eb4db166906ae12ad0f5e6 adds three regressions (two damaged-projection cases and all scenario mutation endpoints CSRF/rate limit). CI 49546740860 was in progress when these notes were authored; no claim of success until logs confirm. Expected collection 684, not yet observed on this revision.
- Final documentation commit has its own push CI; verify actual exact SHA and job logs before accepting. D06 long evidence unchanged (historical), E01–E03 remain open.

## Offline setup

Python 3.12, requirements.txt (tests: requirements-test.txt). Use a trusted private parent, distinct absolute paths for all three state files; on POSIX the Studio parent must be owned and mode 0700, DB/sidecars 0600. Windows testing is supported without claiming equivalent ACL enforcement. Do not place real state under Git.

Set STUDIO_DB_PATH to the Studio database, DB_PATH to the actual middleware database and STUDIO_STAGING_STATE_PATH to the actual staging state path (STATE is also accepted and checked if supplied). These are explicit protected paths; the CLI does not open them as SQLite databases. Never use invented alternate protected paths for an existing deployment. No real secrets or contact data required.

```sh
python -m voice_studio.operator initialize
python -m voice_studio.operator bootstrap-admin --organization "Demo" --login studio-owner
python -m voice_studio.app
```

Bootstrap prompts twice for password, only once on an empty users table. No default credentials or HTTP registration. Migrations are explicit CLI operations; startup fails on missing/unknown/partial schema. Existing schema upgrades create a verified versioned SQLite backup before modification. Do not use the legacy middleware init command or share databases.

The development launcher binds only 127.0.0.1:8081, proxy headers disabled. Host allowlist localhost/127.0.0.1; no CORS exposure or remote deployment instructions. Secure cookies remain mandatory; use HTTPS in API tests (browser localhost security behavior is browser-dependent). Production HTTPS/reverse proxy and embedding are deferred. The health endpoint is /studio/api/v1/health. No HTML editor yet.

## API contract

Prefix /studio/api/v1. JSON requests; request body limit 1 MiB, declared Content-Length required on mutations; transfer-encoding rejected. Error body code/request_id; no raw request echo. Login is same-origin JSON, with durable per-peer and per-login fixed-window limits. All other authenticated mutations require matching CSRF cookie/header X-CSRF-Token and session-bound hash; per-account mutation rate limit. Session and CSRF tokens stored as SHA-256 digests, password salted scrypt. TTL eight hours, one active session per user; new login/rotation revokes old sessions. Secure HttpOnly strict SameSite session cookie; separate readable Secure strict SameSite CSRF cookie.

| Endpoint | Behavior |
|---|---|
| POST /auth/login | login/password; cookie issuance |
| POST /auth/logout | revoke current credential |
| POST /auth/rotate | rotate session/CSRF, revoke previous |
| GET /me | authenticated identity/expiry |
| GET /organizations | enabled memberships |
| GET /scenarios?org_id=... | scoped list with pagination |
| POST /scenarios | org_id, name; empty revision 1 |
| GET /scenarios/{id} | current draft and digest |
| PATCH /scenarios/{id}/draft | expected_revision, graph with next revision and matching scenario_id |
| POST /scenarios/{id}/validate | semantic issues, no publication |
| POST /scenarios/{id}/versions | expected_revision/expected_digest; immutable valid snapshot; repeat same current revision returns existing snapshot |
| POST /versions/{id}/approve | expected_digest; owner/admin; stale unapproved draft rejected; repeat existing approval verified |

Foreign resources 404, role violations 403, revision/digest conflicts 409. Authorization checked in mutation transaction. No arbitrary executable nodes; graph v1 say/ask/end, strict typed fields, required critical terminal routes for valid graph, reachability, bounded visits and terminating default route. Drafts may be incomplete but cannot be snapshotted if invalid. Canonical graph sorts ID-keyed lists, NFC text, sorted JSON keys and SHA-256. Graph digest includes revision, so editing requires new snapshot/approval. Utterance rows are immutable once inserted; verify exact projection and approval evidence before returning existing snapshot or approving. Snapshot and text approval are not audio approval or live publication.

Schema and internal scoped repositories exist for voice profiles, pending assets, planned simulations, utterances, approvals and audit log. No public recording, simulation execution, publication, arbitrary user management or live API. Profile creation and metadata methods are internal; fixture users/profiles in tests are synthetic. Initial owner provisioning only via CLI. UI, product knowledge, real microphone, consent verification, asset QC, manifest and actual playback belong to later F stages. No false successful recording, simulation, CRM or telephone operation.

## Verification

```sh
python -m pytest -q tests/integration/test_f02a_storage.py tests/integration/test_f02b_auth.py tests/integration/test_f02c_graph.py
python -m pytest --collect-only -q tests/unit tests/integration tests/e2e
```

Windows-smoke and windows-b06 dynamically enumerate test_f*.py recursively on dev/voice-scenario-studio and fail on empty enumeration or pytest failure. Linux legacy-collection runs integration/e2e and existing explicit unit suite. New F unit tests in future should be included in an explicit Linux run as well; currently all F tests are integration files. No skip/xfail added. Main and stable D06 branch unchanged. F03 requires explicit owner acceptance of F02. No E gate bypass, ESL imports, originate, call/start or queue/resume routes in Studio.
