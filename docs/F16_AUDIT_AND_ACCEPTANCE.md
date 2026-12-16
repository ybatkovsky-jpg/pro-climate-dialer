# F16 — security, functional, visual and restore audit

Branch: `dev/voice-scenario-studio`. Accepted F15 code `6d3dc91bc6bdaea46f82aded07c7439a836e7fb2`, docs `e257b1bb7917cdf2387f1dd611a3be8d29ceaca8`; owner accepted F15 after code/docs CI and Windows tests. Evidence snapshot through code SHA `609a5938015cca251b2c513cc9d643421aa9ff60`.

**Status: OPEN / evidence review pending. This is the F16 audit register, not final acceptance.** No open blocking defects cannot yet be certified: final main/browser CI, fresh post-cleanup scan, historical credential rotation/history disposition, dependency advisory limitation and owner/independent review remain open. F16 visual inspection completed on the fixed browser artifact; owner visual acceptance remains pending. No F17, live admission, ESL, originate, worker, actual CRM networks or production ledger changes. E-gate remains closed.

Normative source: [F01 architecture and contracts](F01_ARCHITECTURE_AND_CONTRACTS.md), especially §§8, 10–16. The fault-test matrix is §16 in the actual F01 document. F01 §15 defines F16 as full security/functional/visual/restore audit with independent review. Historical D06 acceptance and F17/E/operator/legal gates are unchanged.

## 1. Commit and CI ledger

Main = Voice stability offline workflow, not a merge into main. Actual GitHub status snapshot during preparation; queued/in_progress are not success. The docs commit and its own CI are recorded after creation. Earlier intermediate failures are retained.

| Slice | SHA | Main | Studio frontend |
|---|---|---|---|
| API headers/Host | [bd67bd7](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/bd67bd7) | [49698356237](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49698356237) success | [49698356416](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49698356416) success |
| 96-route inventory | [82b093b](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/82b093b) | [49698464815](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49698464815) success | [49698464782](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49698464782) success |
| CSRF denial audit | [98a6529](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/98a6529) | [49699187492](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49699187492) success | [49699187552](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49699187552) success |
| CSRF/rate/upload tests | [0f6b3ea](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/0f6b3ea) | [49699267327](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49699267327) success | [49699267214](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49699267214) success |
| Frontend CSP/fs | [665cf90](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/665cf90) | [49699380483](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49699380483) success | [49699380488](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49699380488) failure |
| Browser security test | [2a3fabf](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/2a3fabf) | [49699410212](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49699410212) success | [49699410108](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49699410108) failure |
| Blob fetch CSP | [315ced4](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/315ced4) | [49700335525](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49700335525) success | [49700335523](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49700335523) failure |
| Existing file denial/fallback | [b4e100c](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/b4e100c) | [49700363322](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49700363322) success | [49700363283](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49700363283) success |
| Full RBAC/error matrix | [bc09a1b](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/bc09a1b) | [49703864359](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49703864359) failure | [49703864337](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49703864337) success |
| Pinned evidence | [aa879ba](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/aa879ba) | [49705555871](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49705555871) failure | [49705556124](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49705556124) success |
| Current proposal base | [7a73e75](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/7a73e75) | [49706840861](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49706840861) failure | [49706840851](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49706840851) success |
| Distinct CRM binding | [bb9db8b](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/bb9db8b) | [49707927647](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49707927647) success | [49707927657](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49707927657) success |
| DB/migration fault tests | [297ed42](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/297ed42) | [49709398291](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49709398291) success | [49709398081](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49709398081) success |
| Audio recovery/evidence gap | [69798b0](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/69798b0) | [49710278082](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49710278082) success | [49710278102](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49710278102) success |
| Publish/proposal/campaign/CRM races | [e39e482](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/e39e482) | [49710894037](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49710894037) success | [49710894127](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49710894127) success |
| Mobile layout | [d08f1b9](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/d08f1b9) | [49711756254](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711756254) in_progress | [49711756317](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711756317) success |
| Experience table name | [922986e](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/922986e) | [49711806615](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711806615) in_progress | [49711806695](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711806695) success |
| Experiment table name | [8377164](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/8377164) | [49711814098](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711814098) in_progress | [49711814089](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711814089) success |
| Dashboard status labels | [4010370](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/4010370) | [49711830120](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711830120) in_progress | [49711830096](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711830096) in_progress |
| Isolated a11y accounts | [7069377](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/7069377) | [49711892529](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711892529) queued | [49711892561](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711892561) in_progress |
| Desktop/mobile a11y tests | [cdddc97](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/cdddc97) | [49711929625](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711929625) queued | [49711929646](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711929646) success |
| Redacted Git scanner | [888aa01](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/888aa01) | [49712129459](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712129459) queued | [49712129433](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712129433) queued |
| Offline audit job | [40a94b5](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/40a94b5) | [49712231854](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712231854) queued | [49712231744](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712231744) queued |
| Private files gitignore | [392f8a1](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/392f8a1) | [49712315035](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712315035) in_progress | [49712315085](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712315085) success |
| Initial audit register | [e4dd570](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/e4dd570) | [49712854398](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712854398) in_progress | [49712854640](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712854640) success |
| Legacy phone cleanup and backup removal | [1b8fb7b](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/1b8fb7b) | [49713543362](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49713543362) in_progress | [49713543398](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49713543398) success |
| Remaining legacy defaults and staging caller configuration | [e7b2252](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/e7b2252) | [49713937387](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49713937387) in_progress | [49713937516](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49713937516) success |
| Readable mobile analytical tables | [0583fef](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/0583fef) | [49713974980](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49713974980) queued | [49713974963](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49713974963) success |
| Middleware caller ID env-only | [f5b3fe3](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/f5b3fe3) | [49714410102](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49714410102) queued | [49714410037](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49714410037) success |
| UI placeholder and expanded scanner | [12b83b3](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/12b83b3) | [49715430199](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49715430199) queued | [49715430212](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49715430212) in_progress |
| Backup absence and no-phone-default regressions | [609a593](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/609a593) | [49716085267](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49716085267) queued | [49716085272](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49716085272) queued |

Verified main on bb9db8b: offline job 153121057841 success; legacy-collection 153121057960 success (collection and integration/e2e); windows-smoke 153121057419 and windows-b06 153121057968 success, both running all Studio F tests. D06-long job 153121060091 skipped by its existing explicit opt-in condition, not an F16 skip or waiver. Main on 69798b0 (49710278082) and e39e482 (49710894037) subsequently completed successfully; matching Studio frontend succeeded. The exact final post-remediation code and documentation gates are not accepted yet.

### Owner-confirmed local Windows results

| Code SHA | Command | Result |
|---|---|---|
| bc09a1b | python -m pytest tests/integration/test_f16_security.py | 14 collected; owner reported 8 passed / 4 setup errors at interrupted/incomplete report (not a complete final count); proposal pin mismatch |
| aa879ba | same | 11 passed, 3 failed (330 s); stale proposal base |
| 7a73e75 | same | 12 passed, 2 failed (375 s); duplicate CRM binding |
| bb9db8b | same | **14 passed (9m4s)** |
| 297ed42 | python -m pytest tests/integration/test_f16_restore.py | **3 passed (30.7 s)** |
| 69798b0 | same | **6 passed (66.1 s)** |
| e39e482 | same | **9 passed (145 s)** |

These results are supplied by the owner, not independently executed on the owner's Windows machine. Targeted results are not a full local pytest run. The existing CI executes selected legacy unit tests, all integration/e2e in Linux and all Studio F tests plus legacy Windows gates; full local pytest and final SHA results still require evidence. No new skip/xfail or weakened baseline gates.

### Intermediate failure disposition

* 665cf90 / 2a3fabf frontend failures: browser CSP blocked blob fetch; nonexistent .env probe was served HTML fallback. 315ced4 adds only blob: to connect-src. b4e100c distinguishes existing file denial (403) and absent-file exact HTML shell fallback; independent blob fetch, recording tests unchanged. b4e100c frontend and main success.
* bc09a1b: F14 setup unpinned evidence; aa879ba pins the publication triple. aa879ba: variants fixture advanced draft to v2, so submit stale v1 failed; 7a73e75 uses arm B/current draft and asserts submitted. 7a73e75: duplicate portal/external_org; bb9db8b supplies unique binding and asserts 201. Owner reports 14 passed; main and browser success on bb9db8b. These were fixture defects, not relaxation of production validation.
* Earlier failure run causes not independently reclassified beyond supplied owner evidence and verified workflow conclusions.

## 2. Findings and fixes

Severity reflects offline scope; inherited commercial/live risks remain separately blocking. "Fixed" refers to code change; evidence status is explicit.

| ID | Severity | Finding | Fix SHA | Status / proof |
|---|---|---|---|---|
| F16-S01 | P2 | API CSP, frame, permissions, Host envelope and Allow metadata | bd67bd7 | Fixed, main/browser success; F16 security suite 14 passed on bb9db8b |
| F16-S02 | P1 | Rejected authenticated CSRF mutation lacked audit | 98a6529 | Fixed, all non-login mutation probes / denied audit correlation on bb9db8b |
| F16-S03 | P1 | Frontend local filesystem and document policies insufficient | 665cf90, 315ced4, b4e100c | Fixed, CSP blob and existing-file probes; full Studio frontend success on bb9db8b |
| F16-S04 | P1 | No comprehensive 96-route role/foreign-org regression | 82b093b, 0f6b3ea, bc09a1b, aa879ba, 7a73e75, bb9db8b | 14 passed Windows + main/browser success; policy allows editor writes and own dictor recordings only where intended |
| F16-S05 | P1 | Missing broad error/limit/file regression | 0f6b3ea, bc09a1b | 14 passed; strict code/request_id probes, no sensitive echo, owner mutation isolated from manager bucket |
| F16-R01 | P1 | Missing integrated storage fault/restart evidence | 297ed42 | 3 passed Windows, main/browser success |
| F16-R02 | P1 | Missing file corruption/restart and evidence gap repair regression | 69798b0 | 6 passed Windows, main/browser success |
| F16-R03 | P1 | Missing publication rollback/race and competing decisions/replay regression | e39e482 | 9 passed Windows, main/browser success |
| F16-V01 | P2 | Mobile form/grid overflow risk, insufficient touch sizing | d08f1b9 | CSS fixed; F16 26/26, no document overflow; follow-up table fix 0583fef |
| F16-V02 | P2 | Unnamed analytics tables and no keyboard-scroll region | 922986e, 8377164 | Named tables and focusable scroll regions; 24 AX reports verified |
| F16-V03 | P2 | Dashboard falsely described implemented offline functions as future | 4010370 | Corrected role-specific status; reviewed desktop/mobile screenshots |
| F16-V04 | P1 | Cross-screen desktop/mobile accessibility evidence incomplete | 7069377, cdddc97 | 26/26 full Studio frontend, 24 PNG + 24 AX reports verified; corrected artifact reviewed; owner acceptance pending |
| F16-S06 | P0 verification gate (F-R08) | Repository secrets/PII status unknown; old Git history may contain sensitive data | 888aa01, 40a94b5, 392f8a1 | Baseline 125 review + 6 fixture candidates triaged; historical provider credentials found; see F16_GIT_TRIAGE.md. Cleanup committed; fresh scan and rotation/disposition pending |
| F16-S07 | P1 | No verified current advisory dataset | 40a94b5 | Actual artifact: pip-audit unavailable; npm offline cached zero, freshness unverified; no clean vulnerability claim |

| F16-S08 | P1 / F-R08 | Legacy hard-coded real-looking target/caller numbers, private personal message, tracked backup and dialable UI example | 1b8fb7b, e7b2252, f5b3fe3, 12b83b3, 609a593 | Removed from development tree; env-only caller IDs, archived execution guards retained; backup absence/no-default tests added; final legacy CI and re-scan pending |
| F16-S09 | P0 / F-R08 | Historical provider-key literals in two old blobs; additional YC_API_KEY literal in one_shot_call.py; historical insecure defaults | Current source removed in earlier security work; no history rewrite in F16 | Exact historical blob evidence in F16_GIT_TRIAGE.md; owner revoke/rotate and history decision required; no validity test |
| F16-V05 | P2 | Mobile analytics table compressed into letter-level wrapping | 0583fef | Fixed with local minimum-width scrolling and keyboard test; Studio frontend 49713974963 success, corrected PNG inspected |

## 3. Functional and restore evidence

`tests/integration/test_f16_security.py`: 96 declared routes, four roles plus foreign owner; exact inventory, missing/wrong/foreign CSRF, audit, cross-org 404 vs in-org denied 403, session rotation/revocation, limits, upload/path, headers and error envelopes. Some authorized operations intentionally return 409 on stale business state, not permission bypass; identical valid replays are permitted. Roles preserved: manager can edit designated editor/knowledge/proposal drafts, dictor records only own authorized assignments; no write to CRM/finance by manager/dictor.

`tests/integration/test_f16_restore.py`:
1. Real DB writer busy: 503, no partial write, recovery.
2. Exception after business insert: rollback of data/audit; sanitized error.
3. Migration v13 failure after SQL: verified v12 backup and ledger, restart to latest, integrity.
4. Truncated original/PCM: process/publish blocked, prepare not ready, exact restore and immutable derivative.
5. Restart removes orphan PCM/temp; orphan original not served, quota-counted.
6. Evidence dedup, conflicting batch rollback, journal gap audit and source replay.
7. Publish rollback, competing digests, one immutable row and audit; identical replay returns same result.
8. Proposal and campaign concurrent CAS, competing approve/reject, same submit/run dedup; no duplicate versions or assignments.
9. CRM unknown restart/replay, no blind mutation retry, readback and single confirmation/financial attribution.

Experiment concurrency remains covered by the accepted F12 `test_concurrent_assign` (two independent writers, identical assignment, one row/audit), `test_create_pins_and_immutable_assignment` (different stratum 409), immutable designs, observation/stopping replay and no live admission. Experiment API has no PATCH/approve revision endpoint. Concurrent differing observation payloads are not a new F16 test yet.

## 4. Visual/accessibility evidence

`frontend/voice-studio/e2e/acceptance-visual.spec.ts`: desktop 1440×900, mobile 390×844, three groups per viewport. Isolated synthetic F16 org/accounts. Actual Chromium AX tree: named buttons, textboxes, comboboxes, checkboxes, radios, sliders, spinbuttons, tables and links; real API status 200; Russian document language and section names; keyboard login/menu/main focus; document horizontal overflow <= 1px. Existing browser recording and security tests retained. Full-page PNG and JSON per screen.

Actual artifact A: Studio frontend 49711929646, artifact 16961061087, SHA-256 `2f9417060bd78b87bd3dd70c8b1cb2b7a4780ef594b20bca2816189d03697a52`. Download verified, all 24 full-page screenshots reviewed. Embedded Playwright HTML report ZIP decoded to 24 AX JSON bodies. Full suite 26 expected/26 total, zero unexpected/flaky/skipped; 686 named AX control observations; 12 desktop documents 1440/1440 and 12 mobile 390/390, lang ru. Login, main menu focus and section heading assertions passed.

Manual review found P2 on mobile-experience: analytics table columns shrank until headings broke letter by letter despite zero document overflow. Fix 0583fef adds 720px minimum table width, readable cell wrapping, and actual local keyboard ArrowRight scrolling assertion (no timeout increase). Fixed Studio frontend 49713974963 success; artifact 16960879831, SHA-256 `2f1de053174cab71d02d12d6db966788b049fe3b0b34c9820924d7466f2f0330`. Downloaded and verified: 24 PNG, 24 AX JSON, 26/26, 686 controls, no unnamed controls or page overflow. Reviewed corrected mobile-experience crop: readable words, viewport-contained horizontally scrollable table. Other initial/empty-state screens have consistent labels, focus outline and offline warnings. Long forms/navigation require vertical scrolling at 390px (usability limitation, not horizontal clipping); populated graph/audio/CRM workflow evidence remains in existing F03–F15 browser regressions. Not exhaustive WCAG/assistive-technology certification. Owner visual acceptance and latest exact-code/docs browser gate pending.


## 5. Secrets/PII/dependencies

Detailed source-by-source triage: [F16_GIT_TRIAGE.md](F16_GIT_TRIAGE.md). Baseline exact SHA 392f8a1253ba15c5eb52a4ea8aa0e96f73a4b439. Owner local scan: 319 tracked paths, 316 text blobs, omitted {}, review 125, fixture_candidate 6; review kinds 51 env_credential, 44 phone, 29 credential_literal, 1 email. CI history artifact independently matches HEAD counts.

Downloaded and hash-verified artifacts:
- 49712231854 / 16961282718: `d57bb5b6a113d155bf6e1705f2dec9c75a912bb5d3cea0b3a63772de35705399`.
- 49712315035 / 16959664669: `b301877c998702e0fd100aec9b9c429fe32c66eea5079f1ad6e2885b4bc5698a`; non-shallow, 1049 scanned text blobs incl fetched history, 1618 non-blob Git objects omitted (not omitted text blobs). HEAD 131 and history 343 rows, total 474 (457 review, 17 fixture_candidate). Locations/categories only; no secrets reproduced.
- All 125 current review candidates assigned a disposition: 69 synthetic test fixtures, 42 runtime references, 2 operator placeholders, 8 legacy phone hits, 1 tracked backup, 3 false positives. Extended scan also found bare RU numbers, active/staging caller defaults, and dialable UI example outside original +phone rule. Current-tree remediation 1b8fb7b, e7b2252, f5b3fe3, 12b83b3. A04 originally referenced deleted backup; 609a593 replaces that case with stronger absence invariant and adds no-dialable-default/scan regression (no skip/xfail). Configured CALLER_ID is now required for explicit v8 call, and middleware originate uses existing number validation when env is missing; no live invocation. No history rewrite or operator credential changes.
- Historical: two provider-key patterns in exact old blobs, one additional historical YC_API_KEY literal, insecure defaults and legacy contact data. Operator rotation/revocation and history decision remain mandatory; 167 historical test-source candidates not all individually certified, one operator-runbook blob not retrievable; no clean history claim. CSV row-level classification exported separately. Fresh expanded scan on the final code SHA pending.
- Actual dependency reports (both archives): pip_audit installed=false, not_run (no verified offline advisory database); npm audit offline exit 0 cached_report_unverified_freshness with all severity counts zero. This is not a current advisory assessment. Existing pip check, pinned requirements/lockfile and npm build remain compatibility checks only. Current external advisory review/owner-scoped risk disposition required; no registry query made.

## 6. Risk register

| ID | Priority | Residual risk / limit | Disposition |
|---|---|---|---|
| F16-RISK-01 / F-R08 | P0 operator/security gate | Historical provider keys and another non-placeholder YC_API_KEY literal; insecure defaults and legacy contacts; fresh current-tree scan not yet available | Revoke/rotate all exposed or potentially exposed credentials; review provider activity; owner decides coordinated history cleanup/privacy handling. Verify fresh scan and baseline CI. No claim historical exposure removed. |
| F16-RISK-02 / F-R12 | P1 | Advisory database unavailable/unverified offline | Obtain approved advisory review or explicit scoped operator decision; preserve pinned versions and CI |
| F16-RISK-03 | P2 offline scoped limitation / P1 future live contract | F13 offline evidence records source/evidence key and durable source records, not general source/session sequence. | Nonblocking for scoped offline F13: immutable source runs/observations exist, same digest dedup, conflicting batch rollback, collection failure audit and deterministic replay tested. No streaming ingest endpoint or live ordering claim. F01 §11 sequence/out-of-order quarantine required before any ordered live event admission; F17 remains gated. |
| F16-RISK-04 | P2 | Original orphan retained privately and quota-counted; no automatic deletion policy | Operator inspection and retention/cleanup runbook; PCM orphans cleaned, original not served |
| F16-RISK-05 | P2 | Shared peer login budget can temporarily block users on same peer | Preserve limiter, operator monitoring; separate peer/user isolation tested |
| F16-RISK-06 | P2 verification | Initial/empty-state visual review passed with mobile table fix; long mobile forms and populated-state exhaustive WCAG review outside measured subset | Owner visual acceptance, exact final code/docs browser regression; no WCAG certification. |
| F16-RISK-07 | P1 verification | Final main/browser and full local regression evidence not yet complete | Final code/docs CI; full local command with output and exact SHA |
| F16-RISK-08 | P0 live | F01 inherited F-R01/03/05/07/11 plus operator/legal, actual voice/CDR/CRM/atomic cross-store admission | F17/E only after owner decision, not closed by F16 |

## 7. F01–F15 traceability (offline)

| Stage | F16 review/evidence | Status |
|---|---|---|
| F01 | Architecture/contracts §15–16 and this register; explicit §11/F-R08 gaps above | Review pending |
| F02 | Isolated DB/auth/strict graph, RBAC/CSRF 96 routes, migration rollback | F16 security 14 / restore targeted passed |
| F03 | Russian role UI, keyboard and desktop/mobile AX audit | Browser prior success; new visual pending |
| F04 | Graph draft revision/digest, baseline editor tests and CAS | Existing baseline + proposal CAS |
| F05 | Mock structured generation, no implicit publish, RBAC | Existing baseline/security |
| F06 | Knowledge provenance and approval, role gates | Existing baseline/security |
| F07 | Real Chromium capture, upload size/type/traversal, scoped assets | Existing browser and F16 security passed at bb9db8b |
| F08 | PCM/QC, corrupted original/derivative, orphan recovery | F16 restore Windows 6 passed |
| F09 | Recorded offline duplex, cancel/flush/no stale frames | Existing F09/D06 baseline preserved; final CI pending |
| F10 | Simulation/publication pins, rollback and competing digest | F16 restore Windows 9 passed |
| F11 | Campaign admission/limits/suppression, competing CAS and run replay | F16 restore Windows 9 passed |
| F12 | Immutable experiments and concurrent assignment | Existing accepted F12 tests and role matrix; final CI pending |
| F13 | Durable evidence/dedup/atomic gap repair, no invented transcript | F16 restore passed; generic sequence gap noted |
| F14 | Manual proposals, pinned evidence, submit and competing decisions | F16 security/restore Windows passed |
| F15 | Fake CRM typed operations/readback, confirmed revenue only | F15 accepted, F16 replay Windows passed |
| F16 | Full audit and independent review | OPEN |

## 8. Review

Self-review: exact policy and five role subjects, real fixtures rather than fabricated publication rows; preserve permitted editor/dictor actions, identical replay success and 409 for conflicting operations. Confirmed security test failures were fixed without relaxing assertions. Visual artifact and follow-up fixed table proof obtained. Current-tree PII cleanup and revised scanner/A04 tests require final exact-SHA CI and fresh scan proof. Historical non-test secret/default source checks performed; historical test context candidates and inaccessible old blob not silently cleared. F01 §11 general sequence contract is not silently equated with the F13 batch-collection recovery test. D06 long gate remains opt-in as before; no live/production acceptance or readiness score asserted.

Owner review so far: accepted F15, reported the two frontend failures and three RBAC fixture causes, confirmed 14 security and 9 restore tests. These are owner-provided results, not an independent reviewer certificate. Owner review supplied exact baseline scan counts and cleanup instructions. Self-review inspected all 24 screenshots, source candidates and historical high-risk blobs; independent review and owner visual/rotation decisions still outstanding. Do not write an independent review that has not happened.

## 9. Closure checklist — no open blocking defects

- [x] F15 prerequisite accepted by owner.
- [x] Security 14/14 Windows at bb9db8b, matching main/browser success.
- [x] Restore 9/9 Windows at e39e482, matching browser success.
- [ ] Final exact code SHA main (Linux/Windows baseline) + Studio frontend success; full local pytest evidence.
- [x] Actual F16 visual screenshots/AX reports reviewed; P2 mobile table fixed and verified on 0583fef; owner visual acceptance pending.
- [x] Baseline redacted Git scan and all 125 HEAD review dispositions recorded; historical classes/risks recorded.
- [ ] Fresh expanded post-cleanup scan, historical fixture/source follow-up, credential rotation/revocation and owner history decision; F-R08 verification not resolved.
- [ ] Dependency audit limitation reviewed; no unaddressed confirmed blocking advisory.
- [x] F01 §11 sequence contract scoped as nonblocking offline F13; future ordered live contract remains gated.
- [ ] Independent review and owner comments incorporated.
- [ ] **No open blocking defects** independently supported.
- [ ] Final documentation SHA and its own main/browser CI success; owner explicitly accepts F16.

F17 not started. No authorization for live, originate, ESL, worker, real CRM or actual financial settlement. E-gate closed.
