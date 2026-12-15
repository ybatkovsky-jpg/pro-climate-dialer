# F12 — A/B/n offline experiments: acceptance evidence

Branch: `dev/voice-scenario-studio`. Code SHA: `aa99acc1e36671b1fc1254a2a35889c4ff14efee`. F11 accepted by owner on f652cd1. F12b owner-reported Windows result: 16 passed (6m23s). Browser gate success. At preparation, final main gate in progress; this is evidence for acceptance, not a declaration of final closure. Owner acceptance and successful final code/docs CI remain required.

Scope: F01 §9, §13, §15; [F11 acceptance](F11_ACCEPTANCE.md). Studio only; not live admission.

## 1. Commit and CI ledger

Main gate = Voice stability offline (not a merge to main). All statuses observed through GitHub Actions at document preparation. Documentation commit SHA and its CI IDs are not knowable before creating the commit.

| Slice | SHA | Main | Studio frontend |
|---|---|---|---|
| v10 migration | [3f30439](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/3f30439) | [49645549571](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49645549571) failure | [49645549614](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49645549614) success |
| Domain | [e0f4f8a](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/e0f4f8a) | [49645670672](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49645670672) failure | [49645670837](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49645670837) success |
| Migration tests | [d591007](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/d591007) | [49648338215](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49648338215) success | [49648338193](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49648338193) success |
| API | [db7e422](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/db7e422) | [49648386342](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49648386342) success | [49648386362](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49648386362) success |
| Router mount | [66aa0e7](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/66aa0e7) | [49648416310](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49648416310) success | [49648416448](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49648416448) success |
| Randomization tests | [6de8d1d](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/6de8d1d) | [49649627458](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49649627458) success | [49649627424](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49649627424) success |
| Stop fix | [4f44195](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/4f44195) | [49649681656](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49649681656) success | [49649681942](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49649681942) success |
| Outcome/RBAC tests | [696ef25](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/696ef25) | [49649773314](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49649773314) success | [49649773343](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49649773343) success |
| UI | [8e4b9a8](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/8e4b9a8) | [49651939994](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49651939994) in_progress | [49651940143](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49651940143) success |
| Navigation | [bb872c6](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/bb872c6) | [49651981313](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49651981313) in_progress | [49651981497](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49651981497) success |
| App mount | [3d2cf3d](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/3d2cf3d) | [49651989508](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49651989508) in_progress | [49651989572](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49651989572) success |
| Fixture isolation | [7eff447](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/7eff447) | [49652039699](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49652039699) in_progress | [49652039493](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49652039493) success |
| Browser E2E | [aa99acc](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/aa99acc) | [49653110996](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49653110996) in_progress | [49653111106](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49653111106) success |

### Intermediate failures
- 3f30439 / 49645549571 and e0f4f8a / 49645670672: pre-existing F11 migration test expected user_version 9 after full initialize; v10 made the actual version 10 (10 == 9 assertion). d591007 explicitly initializes v8→v9 using MIGRATIONS[:9], then v9→v10 using the full migration list. Baseline checksum, users/org, backup v8/v9, repeated initialization, new tables and foreign_key_check covered. Subsequent gates success. No weakening of migration assertions.
- 4f44195 fixes ordinary observations being accepted after critical/manual stop. Already saved idempotent observations remain replayable; fixed sample enrollment limit permits follow-up of existing assignments. Critical evidence remains admissible for audit subject to the one-observation-per-identity contract.

## 2. F12a backend

- [storage.py](../voice_studio/storage.py): migration v10 appends five offline experiment tables (design, arms, assignments, observations, stops). Unique identity per experiment, immutable records, version/digest pins and stop/suppression checks. Prior migrations unchanged.
- [experiments.py](../voice_studio/experiments.py): fixed design, hypothesis, seed, 2–10 weighted arms, exactly one control, unique published versions, predefined strata, conversion window, baseline, absolute MDE, alpha, target power, enrollment cap and end time. SHA-256 weighted deterministic assignment over experiment ID, identity, seed, stratum and immutable arm/version/digest set. Same identity replays original arm; changed stratum conflicts. Random allocation is not guaranteed exact balance within strata.
- Manual offline observations only; assigned identity, evidence reference, timestamp, answered/converted, critical category. One immutable observation per contact, request key and digest replay/conflict. No telephony evidence or external verification of evidence asserted. Conversion requires answer and is counted within the inclusive window; late observations excluded from in-window metrics.
- Report: per-arm assigned and in-window answered, conversions, rates, mature count, critical count, status and stop evidence. Primary metric conversion/assigned; answered denominator descriptive. Missing or immature outcomes do not justify a winner. Fixed horizon, cap, manual and critical stops; critical overrides KPI. Hard-stop blocks new assignments and ordinary observations. No automatic winner or adaptive allocation.
- [experiment_api.py](../voice_studio/experiment_api.py), [app.py](../voice_studio/app.py): GET/POST /experiments, GET /experiments/{id}, POST assign/observe/stop, GET assignments/report. Owner/admin mutation; manager read; dictor denied; org scoped, CSRF, audit and transactional reauthorization.

### Statistics
Independent equal-size two-proportion normal approximation, two-sided alpha .05, power .8, baseline .10, absolute MDE .05 → 686 per arm (1372 total for A/B). No multiplicity or repeated-look correction; unequal weights and A/B/n require separate power planning. Report exposes target power and sample size orientation, not a computed achieved-power test or significance claim. 10×10 is screening only. No causal inference or production winner from offline synthetic data.

## 3. F12b verification

[test_f12_experiments.py](../tests/integration/test_f12_experiments.py): owner-reported Windows run `python -m pytest tests/integration/test_f12_experiments.py -v`: **16 passed (6m23s)** on 696ef25. Not an independently executed Windows run by report author. Both GitHub gates on 696ef25 success.

Coverage: sample size, deterministic weighted/stratified allocation, real two-publication fixture, immutable design and assignment, digest mismatch, replay, independent concurrent SQLite writers, window boundary and late conversion, separate denominators, duplicate observation, four critical categories, manual/sample-limit stop, RBAC/CSRF/org-scope/audit, absence of live routes. Migration v8→v9→v10 tested separately in F11 regression. No claim of live/media load or actual customer outcome validation.

## 4. F12c UI and real API browser test

[Experiments.tsx](../frontend/voice-studio/src/Experiments.tsx), [navigation.ts](../frontend/voice-studio/src/navigation.ts), [experiments.spec.ts](../frontend/voice-studio/e2e/experiments.spec.ts), [server.py](../frontend/voice-studio/e2e/server.py).

Russian Experiments section: immutable design, published version selector, weights/control, strata and statistical inputs, assignment list, observation entry, per-arm report, manual stop evidence, explicit offline banner and insufficient sample warning. Owner/admin write, manager read, dictor hidden/denied. Dedicated synthetic organization and three separate users isolate F12 publications from F07–F11 queues. Test-specific timeout 120s; recording/campaigns specs and global timeout unchanged.

Browser test builds two real offline publications via API using synthetic WAV and QC; creates experiment in UI, assigns three contacts in two strata, replays assignment, enters two observations, validates per-arm report against actual assignment results, stops with evidence, checks disabled assignment and 409, manager read/no mutation controls/403, dictor no section/403. Browser checks in-window outcomes; late conversion covered by backend F12b only (not a separate browser test). Hard-stop categories covered by backend; browser stop is manual.

Actual artifact report: A control assigned 1, answered 1, converted 0, assigned rate 0%, answered rate 0%; B assigned 2, answered 1, converted 1, assigned rate 50%, answered rate 100%. Mature 0 in both. 686 per arm, MDE 5 pp, alpha .05, power 80%. State open then stopped; reason manual, evidence Synthetic F12 manual safety stop. No real call, no winner.

## 5. Verified screenshots

[Studio frontend 49653111106](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49653111106) success on aa99acc. [Artifact studio-browser-49653111106](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49653111106/artifacts/16933581286), ID 16933581286, 11,213,953 bytes. ZIP SHA-256 d15fc9d8daa58ccfd8a386ab2662fc3563968e10523c953d5f16aac1c384ce9f matches GitHub metadata. Downloaded, extracted and visually inspected. Path inside ZIP: `test-results/experiments-F12-offline-ex-1ed62-comes-report-stop-and-roles/`.

| File | Dimensions | SHA-256 |
|---|---|---|
| 16-f12-experiment-list.png | 1440 × 3960 | cd5c3dc90d8b94544e37880d339e168539f50fb461bc602c425756a639ac11d3 |
| 17-f12-experiment-report.png | 1440 × 4104 | eacd1bc5a8742322ca0f5c567272b402b9aa3a0f759c6d338f4ee0df066d4dd4 |
| 18-f12-experiment-stopped.png | 1440 × 4179 | ae9096a08f692a6541443e2083ef37bf8991dd630c322a97f115a5187cc2e846 |

Artifact expires 2027-03-15 per GitHub metadata; retain separately. PNGs not added as binaries to repository. JSON attachment declared by test; no separate file with original attachment name found in ZIP. Visual review: offline banner, pinned design, report denominators, insufficient sample warning, disabled controls and manual stop evidence visible. UX limitation: long vertical form and dense report headings; improve at later UI audit, not a claim of final visual polish.

## 6. Boundaries and final gate

F13 not started. No live/ESL/originate/worker/production changes. F12 does not authorize actual contacts or calls, does not alter F11 authoritative-admission ADR, does not release E-gate. Statistical report is offline screening. Final code Studio frontend success; final main 49653110996 in progress when this document was prepared. Documentation-only commit CI and owner decision required before formal F12 closure.
