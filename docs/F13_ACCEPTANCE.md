# F13 — Offline experience journal: acceptance evidence

Branch: `dev/voice-scenario-studio`. Code SHA: `3e89810caaf10517ebb1bc1566c3ad2d521fc9a0`. F12 accepted by owner on c6dd248. F13b Windows owner-confirmed: 11 passed (94.8s). Browser gate success. Final code main gate still in progress at document preparation; formal acceptance requires final main and docs CI plus owner decision. No F14 work.

## 1. Commit and CI ledger

Main gate = Voice stability offline (not a merge to main). GitHub Actions status snapshot at preparation. The documentation commit cannot cite its own eventual SHA or CI before creation; record those externally at acceptance.

| Slice | SHA | Main | Studio frontend |
|---|---|---|---|
| v11 schema | [2b9a8db](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/2b9a8db) | [49657485055](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49657485055) failure | [49657485092](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49657485092) success |
| Migration regression | [82ee98d](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/82ee98d) | [49657526744](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49657526744) success | [49657526797](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49657526797) success |
| Journal/collection | [c1fd5f3](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/c1fd5f3) | [49658468838](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49658468838) success | [49658468817](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49658468817) success |
| Analytics/sample | [e209561](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/e209561) | [49659418046](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49659418046) success | [49659417877](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49659417877) success |
| Savepoint | [f0fefdc](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/f0fefdc) | [49659454968](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49659454968) success | [49659454997](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49659454997) success |
| Simulation hook | [d328044](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/d328044) | [49659496326](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49659496326) success | [49659496194](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49659496194) success |
| Observation hook | [d043a27](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/d043a27) | [49659502749](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49659502749) success | [49659502744](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49659502744) success |
| API | [95be865](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/95be865) | [49659550909](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49659550909) success | [49659550955](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49659550955) success |
| Mount | [1110739](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/1110739) | [49659576001](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49659576001) success | [49659575883](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49659575883) success |
| Baseline tests | [9918e94](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/9918e94) | [49660491033](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49660491033) failure | [49660491082](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49660491082) success |
| GET filters fix | [11f8e16](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/11f8e16) | [49661240528](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49661240528) success | [49661240577](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49661240577) success |
| Real source tests | [74a2591](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/74a2591) | [49661330876](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49661330876) failure | [49661330874](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49661330874) success |
| Session fixture fix | [7d88f8e](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/7d88f8e) | [49662046694](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49662046694) success | [49662045537](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49662045537) success |
| UI | [62551de](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/62551de) | [49662690393](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49662690393) success | [49662690293](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49662690293) success |
| Mount UI | [4779362](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/4779362) | [49662719940](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49662719940) success | [49662719930](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49662719930) success |
| Browser fixture | [f5b6eea](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/f5b6eea) | [49662759261](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49662759261) success | [49662759125](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49662759125) success |
| E2E | [0aed9dd](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/0aed9dd) | [49662826021](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49662826021) success | [49662826322](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49662826322) failure |
| Table scope | [e051eca](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/e051eca) | [49664493331](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49664493331) in_progress | [49664493302](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49664493302) failure |
| Test-only peer budget | [0564cc0](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/0564cc0) | [49664530826](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49664530826) in_progress | [49664530859](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49664530859) failure |
| Relative locator | [3e89810](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/3e89810) | [49666361889](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49666361889) in_progress | [49666361878](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49666361878) success |

### Intermediate failures and fixes

- 2b9a8db / 49657485055 failed after migration v11 addition; 82ee98d stages previous migration checks at v10 before testing v11. Subsequent main success. Exact failed assertion not independently inspected for this run.
- 9918e94 / 49660491033: owner Windows 3 failed, 4 passed (21.6s); GET /experience/events returned 422 instead of 200 because FastAPI query-model extraction conflicts with strict Filters and separate org_id/pagination. 11f8e16 uses explicit query parameters and Depends, constructs strict Filters separately for both GET endpoints, retains strict POST body validation. Main success.
- 74a2591 / 49661330876: owner Windows 3 failed, 8 passed (87s); publication/variant fixture login revoked earlier owner session and produced 401. 7d88f8e moves authentication into tests after dependent fixtures. No authentication/session policy change. Main and frontend success; Windows 11 passed (94.8s).
- 0aed9dd / 49662826322: two browser failures (experience analytics locator and recording login peer limit). e051eca sets explicit scope=row and scope=col. This improves semantics but does not fix the actual chained-has locator.
- e051eca / 49664493302 and 0564cc0 / 49664530859: experience locator failure persisted. Owner inspected ARIA snapshot showing rowheader and row already present; nested has locator rooted at analytics was evaluated relative to row. 3e89810 uses page-rooted rowheader predicate; exact text and 50%/100% assertions retained. Other has locators checked in experiments/campaigns/recording specs.
- 0564cc0 changes only frontend/voice-studio/e2e/server.py, running a disposable child process with a wrapper around auth._limit: shared loopback peer budget 30 -> 120 per 300 seconds. Production auth.py unchanged; per-login 5/300s and mutation 60/60s unchanged even in browser test. No production environment override or public bypass. Final full Studio frontend 49666361878 success, including recording.

## 2. Scope and implementation

F01 §13: typed immutable experience journal; manual review and offline evidence only.

- voice_studio/storage.py v11: offline_experience_events, organization/publication/experiment assignment foreign keys, pin guard, unique source/evidence/kind key, UPDATE/DELETE rejection, filter indexes. v1–v10 unchanged. Staged migration regression in tests/integration/test_f11_campaigns.py verifies v8→v9→v10→v11, backup/checksums/users/org/FK integrity.
- voice_studio/experience.py: unknown_question, routing_error, positive_moment, refusal, opt_out, crm_outcome, manual_note. Offline simulation, experiment observation, manual import. Deterministic UUIDv5, input digest, exact replay, conflict 409, atomic batch, org scope, evidence ID/text/turn/node/optional paired timestamps and PCM asset digest. Full publication pin or none; linked experiment assignment must match version and segment.
- Simulation/observation API hooks collect after source persistence inside transaction; savepoint rollback and audit failure on collector error, source retained. Explicit replay via API. Scripted interested classification is a positive signal, not a confirmed sale; fallback is manual review, not automatically a routing error. Original transcript/real timestamps absent from stored trace are not fabricated. Experiment CRM outcome is synthetic offline observation, not an actual CRM integration or verified sale. Journal opt-out is evidence, not a new live admission/suppression mechanism.
- Analytics aggregates kind/source/reason/segment, filters version/experiment/contact/segment/period. Assignment cohorts separate. Experiment answered in-window; counts/rates use distinct experiment/identity units, not event rows. Campaign assigned separately, answered unknown. Simulation-only events counts, not assigned-contact rates. Event filters constrain numerators; cohort filters constrain denominators. Period filters assignment time and event time respectively.
- Proportional stratified sample by kind/source/segment, deterministic SHA-256 ranking and largest-remainder quotas, seed, limit 1–200, population and result digest. Same seed/filter/limit and unchanged population reproduce selection. Small quotas can omit rare strata. No independent proof of statistical representativeness beyond proportional selection on the stored event population. Metadata returned, not a separately persisted sample snapshot; audit records sample action. Manual import maximum 200 events; journal cap 100000/org.
- voice_studio/experience_api.py / app.py: GET /experience/events and /analytics, POST /experience/events and /sample under Studio prefix. Owner/admin manage, manager read, dictor denied; CSRF and transactional reauthorization. No graph/publication updates or live route additions.

## 3. F13b test evidence

tests/integration/test_f13_experience.py: **11 passed (94.8s)** on Windows at 7d88f8e, reported by owner, not independently executed on their Windows machine. Both GitHub gates on that SHA successful.

Coverage: seven kinds/three sources; evidence/pin/identity validation and 422; exact duplicate replay and conflicting batch rollback; immutable triggers; audit; owner/admin/manager/dictor/foreign org; CSRF/no-live; filters/pagination/strict body; proportional seeded sample and limits; real published simulation sources; collection fault injection rollback and recovery; experiment observation auto-collection, separate denominators and filters. Migration coverage in existing staged regression. No real calls.

## 4. F13c browser evidence

frontend/voice-studio/src/Experience.tsx and App.tsx: Russian Experience workspace, nine filters, pagination, source/evidence card, explicit missing evidence labels, cohort analytics, seeded sample, manual import/recollection for owner/admin only. Manager read-only; dictor no section. Explicit offline banner and immutable journal notice.

frontend/voice-studio/e2e/experience.spec.ts: isolated F13 organization and independent owner/dictor/manager users. Two offline publications with real synthetic WAV/QC; unknown and interested simulation runs, two assigned experiment contacts, one answered conversion. Automatic journal events, kind/source filter, evidence/pins, cohort rates, repeated sample full equality and digest, role denials. Individual 120s test timeout; recording/campaigns/experiments specs unchanged. Entire Studio frontend gate success at 3e89810.

Observed analytics: 4 events (unknown_question=1, positive_moment=1, manual_note=1, crm_outcome=1; routing_error/refusal/opt_out=0). 3 simulation events, 1 experiment observation; north=1, simulation=3. Experiment assigned=2, answered=1; CRM outcome 1/2=50% assigned and 1/1=100% answered. Campaign assigned=0, answered unavailable. Sample seed f13-browser-seed, size 3 of 4; repeated full result equal. No real conversion claim.

## 5. Verified screenshots

[Studio frontend 49666361878](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49666361878) success. [Artifact studio-browser-49666361878](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49666361878/artifacts/16939980819), ID 16939980819, 12,099,936 bytes. Downloaded ZIP SHA-256 3684704d705c92ac61d328aad5d091017c61a88cdbd30b0fb1a75451a3b6b855 matches metadata. Extracted and visually inspected all four PNGs. Archive directory: `test-results/experience-F13-real-offlin-1b3c6--analytics-sample-and-roles/`.

| File | Dimensions | SHA-256 |
|---|---|---|
| 19-f13-experience-list.png | 1440 × 3814 | 805e99231b835d4ad56a5592a7df45e790cb5b8b5e838e962b957d4cdee1d0bb |
| 20-f13-experience-evidence.png | 1440 × 4202 | a21768ef899ed437d495cbe47b39ecc17e8a3843a8845979db2780f402200830 |
| 21-f13-experience-analytics.png | 1070 × 1344 | 897d4f035cb65e63fc5ce90adfbba9d07a237d539ab40ddd66abf4a86f809508 |
| 22-f13-experience-sample.png | 1070 × 620 | 688d2d5d59a39a4a7369da7ff2be20cae6d2cda9113b778c3c783c3462fdd310 |

Artifact expires 2027-03-15; retain separately. PNGs not added as repository binaries. Visual limitations: long single-column filters and dense table; later UX improvement, not functional acceptance failure. Sample screenshot digest: 6a390620ed6cb102df858dc6dd36df881cbae1c671f0a79252f38f1dfa0cf3c2.

## 6. Final gate and boundaries

F14 not started. No live/ESL/originate/worker/production changes. Graphs and publications not modified by F13. Existing authoritative admission remains unchanged; E-gate remains closed. This is offline experience collection and manual analysis, not call permission, automatic graph improvement, real CRM write, or production analytics validation. Final code frontend success; main 49666361889 in progress at preparation. Docs-only CI and owner acceptance required before F13 closure.
