# F16 — security, functional, visual and restore audit

Branch: `dev/voice-scenario-studio`. Accepted F15 code `6d3dc91bc6bdaea46f82aded07c7439a836e7fb2`, docs `e257b1bb7917cdf2387f1dd611a3be8d29ceaca8`; owner accepted F15 after code/docs CI and Windows tests. Evidence snapshot through code SHA `392f8a1253ba15c5eb52a4ea8aa0e96f73a4b439`.

**Status: OPEN / evidence review pending. This is the F16 audit register, not final acceptance.** No open blocking defects cannot yet be certified: final main/browser CI, F16 screenshot inspection, Git candidate triage, dependency advisory availability and independent review remain open. No F17, live admission, ESL, originate, worker, actual CRM networks or production ledger changes. E-gate remains closed.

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
| Audio recovery/evidence gap | [69798b0](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/69798b0) | [49710278082](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49710278082) in_progress | [49710278102](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49710278102) success |
| Publish/proposal/campaign/CRM races | [e39e482](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/e39e482) | [49710894037](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49710894037) in_progress | [49710894127](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49710894127) success |
| Mobile layout | [d08f1b9](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/d08f1b9) | [49711756254](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711756254) in_progress | [49711756317](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711756317) success |
| Experience table name | [922986e](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/922986e) | [49711806615](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711806615) in_progress | [49711806695](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711806695) success |
| Experiment table name | [8377164](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/8377164) | [49711814098](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711814098) in_progress | [49711814089](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711814089) success |
| Dashboard status labels | [4010370](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/4010370) | [49711830120](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711830120) in_progress | [49711830096](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711830096) in_progress |
| Isolated a11y accounts | [7069377](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/7069377) | [49711892529](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711892529) queued | [49711892561](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711892561) in_progress |
| Desktop/mobile a11y tests | [cdddc97](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/cdddc97) | [49711929625](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711929625) queued | [49711929646](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49711929646) in_progress |
| Redacted Git scanner | [888aa01](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/888aa01) | [49712129459](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712129459) queued | [49712129433](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712129433) queued |
| Offline audit job | [40a94b5](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/40a94b5) | [49712231854](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712231854) queued | [49712231744](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712231744) queued |
| Private files gitignore | [392f8a1](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/392f8a1) | [49712315035](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712315035) queued | [49712315085](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49712315085) queued |

Verified main on bb9db8b: offline job 153121057841 success; legacy-collection 153121057960 success (collection and integration/e2e); windows-smoke 153121057419 and windows-b06 153121057968 success, both running all Studio F tests. D06-long job 153121060091 skipped by its existing explicit opt-in condition, not an F16 skip or waiver. On e39e482, offline job 153130898642 success; legacy 153130898510, windows-smoke 153130898641 and windows-b06 153130898272 still running at last check. Latest code main/browser are not accepted yet.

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
| F16-R02 | P1 | Missing file corruption/restart and evidence gap repair regression | 69798b0 | 6 passed Windows, browser success; code main pending |
| F16-R03 | P1 | Missing publication rollback/race and competing decisions/replay regression | e39e482 | 9 passed Windows, browser success; code main pending |
| F16-V01 | P2 | Mobile form/grid overflow risk, insufficient touch sizing | d08f1b9 | CSS fixed; prior browser suite success; F16 visual verification pending |
| F16-V02 | P2 | Unnamed analytics tables and no keyboard-scroll region | 922986e, 8377164 | Named tables and focusable scroll regions; prior browser suite success; F16 visual verification pending |
| F16-V03 | P2 | Dashboard falsely described implemented offline functions as future | 4010370 | Corrected role-specific status; CI pending |
| F16-V04 | P1 | Cross-screen desktop/mobile accessibility evidence incomplete | 7069377, cdddc97 | New six browser cases, 24 screenshots/AX JSON intended; actual results and inspection pending |
| F16-S06 | P0 verification gate (F-R08) | Repository secrets/PII status unknown; old Git history may contain sensitive data | 888aa01, 40a94b5, 392f8a1 | Redacted candidate scanner/CI/ignore added; scan artifacts and human triage pending; NOT a clean result |
| F16-S07 | P1 | No verified current advisory dataset | 40a94b5 | Offline-only availability reporting; no claim that dependencies are vulnerability-free |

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

Expected artifact names: `desktop-00-login`, `mobile-00-login`, and each viewport's `home`, `scenarios`, `recording`, `simulator`, `campaigns`, `experience`, `experiments`, `proposals`, `knowledge`, `finance`, `crm` (PNG + JSON). First F16 visual run 49711929646; status in_progress. **No new screenshots received or visually accepted at this snapshot.** New audit is initial/empty-state coverage, not all populated editor states, responsive interactions or exhaustive WCAG/assistive technology conformance. Populated workflows retain existing F03–F15 browser regressions and historical artifacts; F15 screenshots 27–29 accepted by owner (operations and financial report), see [F15 acceptance](F15_ACCEPTANCE.md). These are historical evidence, not substitute for new F16 captures. Verify actual artifacts, screenshots, overflow and keyboard behavior before closure; add fixes if needed.

## 5. Secrets/PII/dependencies

`python -m scripts.f16_offline_scan --history --out f16-audit/git-scan.json`
uses Git blobs, tracked current paths and fetched history, credential and contact heuristics, sensitive filenames; output locations/categories only, no matching secret or PII value. Synthetic markers are candidates, not global allowlisting. Binary/non-UTF8/oversize omissions and shallow status reported. No external credential checks. Git history candidate results require owner/operator triage; confirmed secret requires rotation/remediation and history handling by separately authorized operator. .gitignore prevents accidental staging but does not remove tracked/history content.

Main job `f16-offline-audit` on 49712231854 (job 153135297516) and 49712315035 (job 153135572870) queued. Expected redacted artifact `f16-offline-audit-<run_id>`: `git-scan.json` and `dependencies.json`. No findings count or clean scan conclusion yet.

Existing CI uses pinned requirements/package lock and pip check, npm ci/build. pip-audit not run without verified offline advisory database; job records installation availability. npm audit is explicitly offline only; result is unavailable/inconclusive or cached report of unverified freshness. A cached zero is not proof of no vulnerabilities. No external registry advisory queries, no dependency upgrade without evidence. Manual/current advisory review remains an explicit gate or owner-approved scoped risk; do not mark as passed merely because collection job succeeds.

## 6. Risk register

| ID | Priority | Residual risk / limit | Disposition |
|---|---|---|---|
| F16-RISK-01 / F-R08 | P0 verification blocker | Secrets/PII candidate scan and history triage not yet complete; binary/large content may be omitted | Obtain redacted scan, inspect each review candidate; rotate/remediate confirmed secrets; do not expose values |
| F16-RISK-02 / F-R12 | P1 | Advisory database unavailable/unverified offline | Obtain approved advisory review or explicit scoped operator decision; preserve pinned versions and CI |
| F16-RISK-03 | P1 | Full generic F01 §11 source/session sequence/out-of-order quarantine contract is not exposed by F13 offline evidence schema. F13 dedup and collection failure audit/source replay tested, not arbitrary streaming sequence gap detection | Record as contract gap; owner review required, do not claim full generic journal sequence compliance or live readiness |
| F16-RISK-04 | P2 | Original orphan retained privately and quota-counted; no automatic deletion policy | Operator inspection and retention/cleanup runbook; PCM orphans cleaned, original not served |
| F16-RISK-05 | P2 | Shared peer login budget can temporarily block users on same peer | Preserve limiter, operator monitoring; separate peer/user isolation tested |
| F16-RISK-06 | P1 verification | New visual checks and populated/mobile visual review incomplete | Inspect actual screenshots/AX results and fix failures; no full WCAG claim |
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

Self-review: exact policy and five role subjects, real fixtures rather than fabricated publication rows; preserve permitted editor/dictor actions, identical replay success and 409 for conflicting operations. Confirmed security test failures were fixed without relaxing assertions. Current browser/scan changes require real CI proof. F01 §11 general sequence contract is not silently equated with the F13 batch-collection recovery test. D06 long gate remains opt-in as before; no live/production acceptance or readiness score asserted.

Owner review so far: accepted F15, reported the two frontend failures and three RBAC fixture causes, confirmed 14 security and 9 restore tests. These are owner-provided results, not an independent reviewer certificate. Independent review of final diff, scan candidates, screenshots and residual risks remains outstanding. Do not write an independent review that has not happened.

## 9. Closure checklist — no open blocking defects

- [x] F15 prerequisite accepted by owner.
- [x] Security 14/14 Windows at bb9db8b, matching main/browser success.
- [x] Restore 9/9 Windows at e39e482, matching browser success.
- [ ] Final exact code SHA main (Linux/Windows baseline) + Studio frontend success; full local pytest evidence.
- [ ] Actual F16 visual screenshots/AX reports reviewed, no unresolved blocking visual/a11y failures.
- [ ] Redacted Git scan completed and candidate/omission triage; F-R08 verification resolved.
- [ ] Dependency audit limitation reviewed; no unaddressed confirmed blocking advisory.
- [ ] F01 §11 sequence contract gap disposition agreed.
- [ ] Independent review and owner comments incorporated.
- [ ] **No open blocking defects** independently supported.
- [ ] Final documentation SHA and its own main/browser CI success; owner explicitly accepts F16.

F17 not started. No authorization for live, originate, ESL, worker, real CRM or actual financial settlement. E-gate closed.
