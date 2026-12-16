# F16 — security, functional, visual and restore audit

Branch: `dev/voice-scenario-studio`. Accepted F15 code `6d3dc91bc6bdaea46f82aded07c7439a836e7fb2`, docs `e257b1bb7917cdf2387f1dd611a3be8d29ceaca8`; owner accepted F15 after code/docs CI and Windows tests. Final engineering code SHA `31288421bf34ba637b885ac578a1e80dbf0fc9c6`.

**Status: F16 ENGINEERING ACCEPTED (scoped) — owner acceptance on `cfd8b58716db47076934bda8f558bd7fd0734687`; dependency remediation F16-SEC-DEP-01b/01c/01d completed on `d30b4f8f98e08c7f411b661603141b4f279edd2c`.** Original final code main 49720607718 (attempt 2) and Studio frontend 49720607625, acceptance docs CI 49725029951/49725029955, and remediation code CI 49737947419/49737947514 are successful. No unresolved blocking code/test defect identified within the tested offline engineering scope. This is not unconditional security or production acceptance: F-R08 remains OPEN as a residual P0 owner-action (credential revocation/rotation and history disposition); F16-RISK-02 / F-R12 remains OPEN (P1; 01e–01h not started). Outstanding historical candidate review, owner visual acceptance and independent review remain explicit. Manual UAT remains 0/13. F17 is blocked and has not started. No F17, live admission, ESL, originate, worker, actual CRM networks or production ledger changes. E-gate remains closed.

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
| Mobile layout | [d08f1b9](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/d08f1b9) | [49711756254](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711756254) success | [49711756317](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711756317) success |
| Experience table name | [922986e](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/922986e) | [49711806615](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711806615) success | [49711806695](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711806695) success |
| Experiment table name | [8377164](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/8377164) | [49711814098](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711814098) success | [49711814089](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711814089) success |
| Dashboard status labels | [4010370](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/4010370) | [49711830120](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711830120) success | [49711830096](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711830096) success |
| Isolated a11y accounts | [7069377](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/7069377) | [49711892529](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711892529) success | [49711892561](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711892561) success |
| Desktop/mobile a11y tests | [cdddc97](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/cdddc97) | [49711929625](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711929625) success | [49711929646](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711929646) success |
| Redacted Git scanner | [888aa01](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/888aa01) | [49712129459](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712129459) success | [49712129433](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712129433) success |
| Offline audit job | [40a94b5](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/40a94b5) | [49712231854](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712231854) success | [49712231744](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712231744) success |
| Private files gitignore | [392f8a1](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/392f8a1) | [49712315035](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712315035) success | [49712315085](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712315085) success |
| Initial audit register | [e4dd570](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/e4dd570) | [49712854398](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712854398) success | [49712854640](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712854640) success |
| Legacy phone cleanup and backup removal | [1b8fb7b](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/1b8fb7b) | [49713543362](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49713543362) failure | [49713543398](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49713543398) success |
| Remaining legacy defaults and staging caller configuration | [e7b2252](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/e7b2252) | [49713937387](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49713937387) failure | [49713937516](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49713937516) success |
| Readable mobile analytical tables | [0583fef](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/0583fef) | [49713974980](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49713974980) failure | [49713974963](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49713974963) success |
| Middleware caller ID env-only | [f5b3fe3](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/f5b3fe3) | [49714410102](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49714410102) failure | [49714410037](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49714410037) success |
| UI placeholder and expanded scanner | [12b83b3](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/12b83b3) | [49715430199](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49715430199) failure | [49715430212](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49715430212) success |
| Backup absence and no-phone-default regressions | [609a593](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/609a593) | [49716085267](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49716085267) failure | [49716085272](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49716085272) success |

| Initial revised audit docs | [25bb07b](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/25bb07b) | [49716360736](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49716360736) failure | [49716360675](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49716360675) success |
| Explicit synthetic E2E caller ID (final code) | [3128842](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/3128842) | [49720607718](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49720607718) success (attempt 2) | [49720607625](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49720607625) success |
| F16 acceptance documentation (owner scoped acceptance) | [cfd8b58](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/cfd8b58716db47076934bda8f558bd7fd0734687) | [49725029951](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49725029951) success | [49725029955](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49725029955) success |
| F16-SEC-DEP-01b/01c/01d (dependency-only code) | [d30b4f8](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/d30b4f8f98e08c7f411b661603141b4f279edd2c) | [49737947419](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49737947419) success | [49737947514](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49737947514) success; 26 passed; artifact 16971945073 |

Verified main on bb9db8b: offline job 153121057841 success; legacy-collection 153121057960 success (collection and integration/e2e); windows-smoke 153121057419 and windows-b06 153121057968 success, both running all Studio F tests. D06-long job 153121060091 skipped by its existing explicit opt-in condition, not an F16 skip or waiver. Main on 69798b0 (49710278082) and e39e482 (49710894037) subsequently completed successfully; matching Studio frontend succeeded. Final code main 49720607718 attempt 2: offline, legacy-collection, windows-smoke, windows-b06 and f16-offline-audit all success (verified job conclusions). Existing opt-in d06-long skipped as designed. Studio frontend 49720607625 success. Acceptance docs cfd8b58: both push workflows completed successfully; owner accepted F16 engineering (scoped). Remediation code d30b4f8: offline, legacy-collection, windows-smoke, windows-b06 and f16-offline-audit succeeded; existing opt-in d06-long skipped as designed. Studio frontend succeeded (26 passed, artifact 16971945073). The SHA and CI of this subsequent documentation-only update must be recorded externally after creation; no self-referential commit or extra documentation push is required.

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

These results are supplied by the owner, not independently executed on the owner's Windows machine. Targeted results are not a full local pytest run. The existing CI executes selected legacy unit tests, all integration/e2e in Linux and all Studio F tests plus legacy Windows gates; final SHA CI is green; a separate full local Windows pytest run was not performed/confirmed, and targeted owner-reported runs remain distinct from CI. No new skip/xfail or weakened baseline gates.

### Intermediate failure disposition

* 665cf90 / 2a3fabf frontend failures: browser CSP blocked blob fetch; nonexistent .env probe was served HTML fallback. 315ced4 adds only blob: to connect-src. b4e100c distinguishes existing file denial (403) and absent-file exact HTML shell fallback; independent blob fetch, recording tests unchanged. b4e100c frontend and main success.
* bc09a1b: F14 setup unpinned evidence; aa879ba pins the publication triple. aa879ba: variants fixture advanced draft to v2, so submit stale v1 failed; 7a73e75 uses arm B/current draft and asserts submitted. 7a73e75: duplicate portal/external_org; bb9db8b supplies unique binding and asserts 201. Owner reports 14 passed; main and browser success on bb9db8b. These were fixture defects, not relaxation of production validation.
* Legacy cleanup sequence 1b8fb7b, e7b2252, 0583fef, f5b3fe3, 12b83b3, 609a593 and 25bb07b: main legacy-collection failed (verified job conclusions). Owner identified six failing `test_real_esl_originate_contract_at_api` cases in `tests/e2e/test_dialer_e2e.py` after removal of production CALLER_ID default (609a593: 6 failed, 781 passed, 761 s). Do not attribute identical per-test counts/causes to every earlier run without individual logs. 3128842 configures an explicit synthetic caller ID in the test harness (env and core module) and checks the exact caller ID in the mocked ESL command. Production default remains absent; validation unchanged. Final legacy-collection green.
* Final code main 49720607718 attempt 1: owner reported known D06 baseline flake `DurableProviderSelectorTests.test_concurrent_selectors_only_one_wins`, `PermissionError: private file must be regular and have one link`. No code change for this failure; owner reran failed jobs on identical SHA. Attempt 2 completed success (all five required jobs green). This does not claim that the baseline race/flakiness is fixed; retain residual risk below.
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
| F16-S06 | P0 verification gate (F-R08) | Repository secrets/PII status unknown; old Git history may contain sensitive data | 888aa01, 40a94b5, 392f8a1 | Baseline 125 review + 6 fixture candidates triaged; historical provider credentials found; see F16_GIT_TRIAGE.md. Cleanup committed; expanded post-cleanup scan obtained; historical rotation/disposition remains OPEN owner-action |
| F16-S07 | P1 | No verified current advisory dataset at baseline | 40a94b5; d30b4f8 | Baseline offline report inconclusive; owner OSV/GHAD review identified active advisories and approved remediation 01b–01d; owner OSV check of new CI Python graph reported zero active advisories for 46 packages. Partial remediation complete; full dependency audit and 01e–01h remain OPEN. See §5.1. |
| F16-S08 | P1 / F-R08 | Legacy hard-coded real-looking target/caller numbers, private personal message, tracked backup and dialable UI example | 1b8fb7b, e7b2252, f5b3fe3, 12b83b3, 609a593 | Removed from development tree; env-only caller IDs, archived execution guards retained; backup absence/no-default tests added; post-cleanup scan obtained; final legacy CI green after 3128842 |
| F16-S09 | P0 / F-R08 | Historical provider-key literals in two old blobs; additional YC_API_KEY literal in one_shot_call.py; historical insecure defaults | Current source removed in earlier security work; no history rewrite in F16 | Exact historical blob evidence in F16_GIT_TRIAGE.md; owner revoke/rotate and history decision required; no validity test |
| F16-V05 | P2 | Mobile analytics table compressed into letter-level wrapping | 0583fef | Fixed with local minimum-width scrolling and keyboard test; Studio frontend 49713974963 success, corrected PNG inspected |

| F16-R04 | P1 test fixture | Legacy E2E harness relied on removed production caller ID | 3128842 | Fixed using explicit synthetic caller ID; final legacy-collection success; no production default restored |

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

Manual review found P2 on mobile-experience: analytics table columns shrank until headings broke letter by letter despite zero document overflow. Fix 0583fef adds 720px minimum table width, readable cell wrapping, and actual local keyboard ArrowRight scrolling assertion (no timeout increase). Fixed Studio frontend 49713974963 success; artifact 16960879831, SHA-256 `2f1de053174cab71d02d12d6db966788b049fe3b0b34c9820924d7466f2f0330`. Downloaded and verified: 24 PNG, 24 AX JSON, 26/26, 686 controls, no unnamed controls or page overflow. Reviewed corrected mobile-experience crop: readable words, viewport-contained horizontally scrollable table. Other initial/empty-state screens have consistent labels, focus outline and offline warnings. Long forms/navigation require vertical scrolling at 390px (usability limitation, not horizontal clipping); populated graph/audio/CRM workflow evidence remains in existing F03–F15 browser regressions. Not exhaustive WCAG/assistive-technology certification. Final exact-code Studio frontend 49720607625 success. Owner visual acceptance remains pending; acceptance docs cfd8b58 and remediation d30b4f8 browser CI succeeded. Manual UAT remains 0/13.


## 5. Secrets/PII/dependencies

Detailed source-by-source triage: [F16_GIT_TRIAGE.md](F16_GIT_TRIAGE.md). Baseline exact SHA 392f8a1253ba15c5eb52a4ea8aa0e96f73a4b439. Owner local scan: 319 tracked paths, 316 text blobs, omitted {}, review 125, fixture_candidate 6; review kinds 51 env_credential, 44 phone, 29 credential_literal, 1 email. CI history artifact independently matches HEAD counts.

Downloaded and hash-verified artifacts:
- 49712231854 / 16961282718: `d57bb5b6a113d155bf6e1705f2dec9c75a912bb5d3cea0b3a63772de35705399`.
- 49712315035 / 16959664669: `b301877c998702e0fd100aec9b9c429fe32c66eea5079f1ad6e2885b4bc5698a`; non-shallow, 1049 scanned text blobs incl fetched history, 1618 non-blob Git objects omitted (not omitted text blobs). HEAD 131 and history 343 rows, total 474 (457 review, 17 fixture_candidate). Locations/categories only; no secrets reproduced.
- All 125 current review candidates assigned a disposition: 69 synthetic test fixtures, 42 runtime references, 2 operator placeholders, 8 legacy phone hits, 1 tracked backup, 3 false positives. Extended scan also found bare RU numbers, active/staging caller defaults, and dialable UI example outside original +phone rule. Current-tree remediation 1b8fb7b, e7b2252, f5b3fe3, 12b83b3. A04 originally referenced deleted backup; 609a593 replaces that case with stronger absence invariant and adds no-dialable-default/scan regression (no skip/xfail). Configured CALLER_ID is now required for explicit v8 call, and middleware originate uses existing number validation when env is missing; no live invocation. No history rewrite or operator credential changes.
- Historical: two provider-key patterns in exact old blobs, one additional historical YC_API_KEY literal, insecure defaults and legacy contact data. Operator rotation/revocation and history decision remain mandatory; 167 historical test-source candidates not all individually certified, one operator-runbook blob not retrievable; no clean history claim. CSV row-level classification exported separately. Expanded post-cleanup scan obtained on 609a593; final code 3128842 changes only the synthetic E2E harness; its f16-offline-audit job succeeded. No assertion that every expanded candidate is verified or that history is clean.
- Post-cleanup evidence: [main 49716085267](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49716085267), artifact `16961348482` (`f16-offline-audit-49716085267`), GitHub-reported SHA-256 `5d8e3495ebb9fdfe93bd909a536b10fbc27ce3454eb96e499d44bb3b24c341c3`. Owner-reported scan on `609a593`: 319 tracked paths, 1078 scanned text blobs, 1637 omitted non-blob objects, 1179 review + 18 fixture_candidate (1197 total). HEAD review: phone_ru_bare 154, env_credential 50, phone 36, credential_literal 29. History review reported: phone_ru_bare 545, env_credential 178, phone 94, credential_literal 88. These listed buckets total 1174, not 1179; the five remaining review hits are not assigned invented categories/counts. Two historical provider_token locations are ari_agent_v3.py:24 (cbd16020…) and proklimat_agi_dialog.py:16 (c00b3c2b…); additional historical credential literal one_shot_call.py:9 (71ecf973…). The expanded detector increases candidate coverage, not the count of verified real PII/secrets. These counts were supplied by owner, not independently recomputed from this archive in this final documentation pass. Full expanded historical/fixture triage and rotation/history disposition are owner-action; no zero-findings claim.
- Actual dependency reports (baseline archives and owner-reported post-cleanup result): pip_audit installed=false, not_run (no verified offline advisory database); npm audit offline exit 0 cached_report_unverified_freshness with all severity counts zero. This is not a current advisory assessment. Existing pip check, pinned requirements/lockfile and npm build remain compatibility checks only. This describes the historical offline baseline only; no registry query was made by that offline job. Subsequent owner-provided external advisory review and authorized remediation are recorded below.

### 5.1. F16-SEC-DEP-01 — scoped dependency remediation (01b/01c/01d)

Owner reviewed and accepted corrected advisory report v2.0 on 2026-12-16. Baseline `cfd8b58716db47076934bda8f558bd7fd0734687`; remediation `d30b4f8f98e08c7f411b661603141b4f279edd2c`. Counts and advisory assessment below are owner-provided OSV/GitHub Advisory Database (GHAD) findings; not a claim that the assistant independently reran the complete advisory dataset. Withdrawn or unverified/nonexistent IDs are excluded.

| Package / scope | Baseline version | Active baseline findings | Remediated version |
|---|---|---|---|
| aiohttp / runtime | 3.13.3 | 41 GHSA (High/Medium/Low) | 3.14.5 |
| Starlette / runtime transitive | 0.50.0 (actual CI installation) | 4 GHSA: GHSA-82w8-qh3p-5jfq, GHSA-wqp7-x3pw-xc5r, GHSA-x746-7m8f-x49c, GHSA-86qp-5c8j-p5mr | 1.3.1 (explicit pin) |
| python-multipart / runtime | 0.0.29 | 4 GHSA including GHSA-5rvq-cxj2-64vf (High) | 0.0.34 |
| Vite / dev and CI | 6.4.1 | 9 active database advisories including GHSA-p9ff-h696-f583; additional repository-published [GHSA-p4f5-76q4-ffq7](https://github.com/vitejs/vite/security/advisories/GHSA-p4f5-76q4-ffq7), absent from global GHAD and excluded from the count of nine | 6.4.6 (repository advisory also patched) |
| pytest / test and CI | 9.0.2 | 1 GHSA: GHSA-6w46-j5rx-g56g | 9.0.3 |
| FastAPI / runtime | 0.128.2 | 0 direct active advisories per owner; requires Starlette <0.51.0, preventing the Starlette fix | 0.133.0 (allows Starlette 1.3.1) |

59 active database package/advisory matches at baseline (not a deduplicated CVE total), plus the separately tracked Vite repository advisory. httpx 0.28.1 had zero active advisories per owner and remains unchanged; picomatch 4.0.7 had only a withdrawn advisory, excluded. No unverified FastAPI/HTTPX or withdrawn picomatch findings retained.

- Authorized scope: 01b FastAPI/Starlette; 01c aiohttp/python-multipart; 01d pytest/Vite. One dependency-only commit modifies four files: requirements.txt, requirements-test.txt, frontend/voice-studio/package.json and package-lock.json. No business code, tests, workflows, Node or Actions changes. Uvicorn 0.48.0 and httpx 0.28.1 unchanged; multidict resolved to 7.3.0 in CI.
- Verified CI on the exact remediation SHA: [Voice stability offline 49737947419](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49737947419) — five required jobs success; d06-long skipped by existing opt-in condition. [Studio frontend 49737947514](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49737947514) — success; pip check reports no broken requirements; npm ci/build and 26 browser tests pass; [artifact 16971945073](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49737947514/artifacts/16971945073). CI logs confirm new Python versions.
- Owner independently checked the new CI Python graph (46 packages) through OSV: 0 active advisories reported. Owner also confirmed the target versions via OSV/GHAD and Vite repository advisory patched in 6.4.6. This is a scoped, dated owner-provided check, not an independent reviewer certificate or a guarantee for every platform, native component or future advisory. Full online pip-audit and npm audit were not run; offline cached results do not prove current safety.
- Owner accepts 01b/01c/01d as completed. F16-RISK-02 / F-R12 remains OPEN (P1). 01e reproducible transitive Python lockfiles, 01f Node 22.16.0 to 22.24.0 verification/update, 01g verified GitHub Actions full-SHA pinning and 01h online security gate are NOT STARTED; no authorization to implement them in this slice. Native dependencies and complete cross-platform graph/advisory coverage remain unverified. No F17 or production clearance.

## 6. Risk register

| ID | Priority | Residual risk / limit | Disposition |
|---|---|---|---|
| F16-RISK-01 / F-R08 | P0 operator/security gate | Historical provider keys and another non-placeholder YC_API_KEY literal; insecure defaults and legacy contacts; expanded current-tree scan obtained; candidate review and historical exposure remain | Revoke/rotate all exposed or potentially exposed credentials; review provider activity; owner decides coordinated history cleanup/privacy handling. Final code CI green; expanded scan obtained. Remaining candidate review and credential/history actions OPEN. No claim historical exposure removed. |
| F16-RISK-02 / F-R12 | P1 OPEN | Baseline offline dataset inconclusive; owner external OSV/GHAD review and remediation 01b–01d complete; owner OSV check of 46 new CI Python packages reports zero active advisories | Keep OPEN: 01e Python transitive lockfiles, 01f Node, 01g Actions SHA, 01h online security gate not started; full online pip-audit/npm audit not run; native/cross-platform coverage remains incomplete. Separate owner approval required. |
| F16-RISK-03 | P2 offline scoped limitation / P1 future live contract | F13 offline evidence records source/evidence key and durable source records, not general source/session sequence. | Nonblocking for scoped offline F13: immutable source runs/observations exist, same digest dedup, conflicting batch rollback, collection failure audit and deterministic replay tested. No streaming ingest endpoint or live ordering claim. F01 §11 sequence/out-of-order quarantine required before any ordered live event admission; F17 remains gated. |
| F16-RISK-04 | P2 | Original orphan retained privately and quota-counted; no automatic deletion policy | Operator inspection and retention/cleanup runbook; PCM orphans cleaned, original not served |
| F16-RISK-05 | P2 | Shared peer login budget can temporarily block users on same peer | Preserve limiter, operator monitoring; separate peer/user isolation tested |
| F16-RISK-06 | P2 verification | Initial/empty-state visual review passed with mobile table fix; long mobile forms and populated-state exhaustive WCAG review outside measured subset | Owner visual acceptance pending; acceptance docs and remediation browser CI green; manual UAT 0/13; no WCAG certification. |
| F16-RISK-07 | P1 verification | Original final code, acceptance docs and remediation code CI green; separate full local regression not confirmed | Preserve distinction between owner local targeted evidence and full CI. Record this follow-up docs SHA/run results externally. |
| F16-RISK-09 | P2 baseline flakiness | D06 concurrent selector private-file nlink failure on attempt 1; same SHA passed on rerun | Retain evidence; no code change or masking; investigate separately if recurring. |
| F16-RISK-08 | P0 live | F01 inherited F-R01/03/05/07/11 plus operator/legal, actual voice/CDR/CRM/atomic cross-store admission | F17/E only after owner decision, not closed by F16 |

## 7. F01–F15 traceability (offline)

| Stage | F16 review/evidence | Status |
|---|---|---|
| F01 | Architecture/contracts §15–16 and this register; explicit §11/F-R08 gaps above | Review pending |
| F02 | Isolated DB/auth/strict graph, RBAC/CSRF 96 routes, migration rollback | F16 security 14 / restore targeted passed |
| F03 | Russian role UI, keyboard and desktop/mobile AX audit | Visual/a11y verified; final code browser green |
| F04 | Graph draft revision/digest, baseline editor tests and CAS | Existing baseline + proposal CAS |
| F05 | Mock structured generation, no implicit publish, RBAC | Existing baseline/security |
| F06 | Knowledge provenance and approval, role gates | Existing baseline/security |
| F07 | Real Chromium capture, upload size/type/traversal, scoped assets | Existing browser and F16 security passed at bb9db8b |
| F08 | PCM/QC, corrupted original/derivative, orphan recovery | F16 restore Windows 6 passed |
| F09 | Recorded offline duplex, cancel/flush/no stale frames | Existing F09/D06 baseline preserved; final code CI green (attempt 2) |
| F10 | Simulation/publication pins, rollback and competing digest | F16 restore Windows 9 passed |
| F11 | Campaign admission/limits/suppression, competing CAS and run replay | F16 restore Windows 9 passed |
| F12 | Immutable experiments and concurrent assignment | Existing accepted F12 tests and role matrix; final code CI green |
| F13 | Durable evidence/dedup/atomic gap repair, no invented transcript | F16 restore passed; generic sequence gap noted |
| F14 | Manual proposals, pinned evidence, submit and competing decisions | F16 security/restore Windows passed |
| F15 | Fake CRM typed operations/readback, confirmed revenue only | F15 accepted, F16 replay Windows passed |
| F16 | Full offline engineering audit | Engineering ACCEPTED (scoped) on cfd8b58; remediation 01b–01d complete on d30b4f8; residual owner gates OPEN |

## 8. Review

Self-review: exact policy and five role subjects, real fixtures rather than fabricated publication rows; preserve permitted editor/dictor actions, identical replay success and 409 for conflicting operations. Confirmed security test failures were fixed without relaxing assertions. Visual artifact and follow-up fixed table proof obtained. Current-tree PII cleanup and revised scanner/A04 tests covered by final green code CI and post-cleanup scan evidence; E2E caller fixture corrected without restoring production defaults. Historical non-test secret/default source checks performed; historical test context candidates and inaccessible old blob not silently cleared. F01 §11 general sequence contract is not silently equated with the F13 batch-collection recovery test. D06 long gate remains opt-in as before; no live/production acceptance or readiness score asserted.

Owner review so far: accepted F15, reported the two frontend failures and three RBAC fixture causes, confirmed 14 security and 9 restore tests. These are owner-provided results, not an independent reviewer certificate. Owner review supplied exact baseline scan counts and cleanup instructions. Self-review inspected all 24 screenshots, source candidates and historical high-risk blobs; independent review and owner visual/rotation decisions still outstanding. Owner confirmed final code CI attempt 2 and supplied post-cleanup scan statistics; final job conclusions independently checked. Owner explicitly accepted scoped F16 engineering on cfd8b58 after both docs CI succeeded, and accepted dependency remediation 01b–01d on d30b4f8 after both code CI succeeded and owner OSV/GHAD review. F-R08 and F16-RISK-02 remain OPEN. Independent review has not been performed or claimed; owner visual acceptance and manual UAT (0/13) remain outstanding.

## 9. Closure checklist — no open blocking defects

- [x] F15 prerequisite accepted by owner.
- [x] Security 14/14 Windows at bb9db8b, matching main/browser success.
- [x] Restore 9/9 Windows at e39e482, matching browser success.
- [x] Final exact code SHA 3128842 main 49720607718 success (attempt 2; all five required jobs) + Studio frontend 49720607625 success.
- [ ] Separate full local pytest evidence (not performed/confirmed; full CI gates green, targeted local results recorded).
- [x] Actual F16 visual screenshots/AX reports reviewed; P2 mobile table fixed and verified on 0583fef; owner visual acceptance pending.
- [x] Baseline redacted Git scan and all 125 HEAD review dispositions recorded; historical classes/risks recorded.
- [x] Fresh expanded post-cleanup scan on 609a593 recorded; final code audit job green.
- [ ] F-R08 residual P0 owner-action: historical and remaining expanded candidate follow-up, credential rotation/revocation and owner history decision; OPEN.
- [x] Owner external advisory review and dependency remediation 01b–01d completed; exact d30b4f8 CI green and owner-reported OSV check of 46 Python packages has zero active advisories.
- [ ] F16-RISK-02 remains OPEN: full online pip-audit/npm audit not run; 01e–01h not started (Python lockfiles, Node, Actions SHA, security gate).
- [x] F01 §11 sequence contract scoped as nonblocking offline F13; future ordered live contract remains gated.
- [ ] Independent review and owner comments incorporated.
- [x] No known unresolved blocking code/test defect in the tested offline engineering scope; final code gates green.
- [ ] Unconditional security/production clearance and independent review remain OPEN; F-R08 explicitly excluded from engineering closure.
- [x] Acceptance docs cfd8b58 main 49725029951 and browser 49725029955 success; owner F16 engineering acceptance (scoped) confirmed.
- [ ] Record this follow-up docs SHA and both push CI results externally after creation; do not self-reference or require another docs commit.

F17 not started and blocked by F-R08 and the existing E/operator/legal gates. No authorization for live, originate, ESL, worker, real CRM or actual financial settlement. E-gate closed.
