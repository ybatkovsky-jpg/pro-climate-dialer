# F16 Git candidate triage — redacted

Evidence: exact baseline `392f8a1253ba15c5eb52a4ea8aa0e96f73a4b439`, audit artifact 16959664669 (run 49712315035), independently compared with artifact 16961282718 (run 49712231854). 319 tracked paths; owner HEAD-only 316 unique text blobs, omitted {}; CI --history 1049 text blobs, 1618 non-blob objects excluded, non-shallow. Same HEAD 125 review + 6 fixture candidates. Values not recorded; counts are regex hits, not unique secrets or people. Source inspection included all 319 baseline paths, exact matched contexts and historical non-test credential blobs (one old runbook blob unavailable). The baseline report is historical evidence, not a new scan of remediated HEAD.

## Current baseline 125 review hits

| Class | Review | Additional fixture_candidate | Decision |
|---|---:|---:|---|
| Synthetic test fixture | 69 | 3 | Retain synthetic-only offline fixtures, no real provider calls; not proof of phone ownership |
| Runtime/environment reference | 42 | 2 | Retain variable reads, not literals |
| Documented placeholder | 2 | 1 | Retain |
| Legacy contact PII | 8 | 0 | Remove hard-coded values from current development tree |
| Archived backup | 1 | 0 | Remove file; ignore suffixed backups |
| False positives | 3 | 0 | Retain actual code, record reason |
| Total | 125 | 6 | All baseline HEAD candidates assigned disposition |

Exact paths/lines from report below (E=env_credential, C=credential_literal, P=phone, M=email; repeated line means multiple matches). No raw candidate values.

| Path(s) | Matched lines | Class / disposition |
|---|---|---|
| .env.example | M22 | Reserved example; retain |
| ari_agent.py; ari_agent_v2.py; ari_agent_v4.py | E26; E26; E37 | Environment reads; retain |
| ari_agent_v4.py.bak.vosk | E31 | Environment read inside tracked backup; removed 1b8fb7b |
| ari_agent_v5.py; ari_agent_v6.py | E30,39; E34,49 | Environment reads; retain |
| call_novofon.py | P27 | Legacy caller ID; env-only 1b8fb7b |
| config/settings.yaml | C22 | Environment substitution; retain reference; caller ID separate bare number removed e7b2252 |
| core/esl_client.py; core/realtime_client.py; core/telephony_contract.py | E39; E43; E32 | Runtime env/validated config; retain; caller ID separate bare number removed f5b3fe3 |
| core/yandex_duplex.py | C94 | Error code mapping, not credential |
| deploy/cron/daily_metrics.sh | C27,E27 | Shell environment substitution; retain |
| docs/E_OPERATOR_RUNBOOK.md | E43,45 | Operator placeholders; retain |
| docs/F11_ACCEPTANCE.md | P66 | Reserved synthetic contact; retain historical test evidence |
| frontend/voice-studio/e2e/campaigns.spec.ts | P101,102,103,104,108,125,126,139 | Synthetic browser contacts |
| frontend/voice-studio/e2e/crm-finance.spec.ts | P69,70 | Synthetic browser contacts |
| frontend/voice-studio/e2e/experience.spec.ts | P69,70 | Synthetic browser contacts |
| frontend/voice-studio/e2e/experiments.spec.ts | P97,139,145 | Synthetic browser contacts / generated prefix |
| frontend/voice-studio/src/Campaigns.tsx | P27 | Date.now() duration arithmetic, false positive |
| fs_ai_agent.py | E30,33,40 | Environment reads; bare caller ID removed 1b8fb7b |
| fs_ai_agent_v2.py | E29,36; P41 | Env reads; legacy target removed 1b8fb7b |
| fs_ai_agent_v3.py | E28,36; P41 | Same |
| fs_ai_agent_v4.py | E28,37; P42 | Same |
| fs_ai_agent_v5.py | E33,42; P47 | Same |
| fs_ai_agent_v6.py | E51,60; P65 | Same |
| fs_ai_agent_v7.py | E41; P55 | Same |
| fs_ai_agent_v8.py | E63,66,73 | Environment reads; caller ID bare default removed e7b2252 |
| make_call.py | P7 | Legacy dialable example removed 1b8fb7b |
| middleware/auth.py; middleware/bitrix.py | E25,27,108,109,146,147; E85,86 | Runtime env/parsed tokens; retain |
| proklimat_agi_dialog.py; scripts/generate_audio_cache.py; scripts/staging_duplex_call.py | E19; E50; E49 | Env/validated config; retain |
| tests/conftest.py; tests/integration/d01_harness.py | C34,34 E34; C95 E95 | Mock tokens |
| tests/integration/test_a04_security.py | C96 | Negative insecure-default assertion, not deployed credential |
| tests/integration/test_b08_dialogue.py; test_c04_queue.py | P129; P162 | Synthetic call fixtures |
| tests/integration/test_d01_smoke.py | C273 | Mock token |
| tests/integration/test_d02_security.py | C169,173,173,210,224,255 | Synthetic token storage/invalid data |
| tests/integration/test_d03_full_path.py | C787 E787 | Offline test secret |
| tests/integration/test_d04_deploy.py | C19,20,21 | Test configuration |
| tests/integration/test_d05_audit.py | M29 | Escaped pytest decorator in synthetic source, false positive |
| tests/integration/test_d06_operator_cli.py | C28,29,29,134 E29 M102 | Test secrets and reserved email |
| tests/integration/test_f02b_auth.py | C13,115,123 E13 | Synthetic/invalid login inputs |
| tests/integration/test_f05_generation.py | C249 | Synthetic mock-generation credential |
| tests/integration/test_f11_campaigns.py; test_f13_experience.py; test_f15_crm.py | P22; P51; P23,232 | Synthetic offline identities |
| tests/integration/test_f16_security.py | C161 P282,285,301 | Invalid-input sentinel and synthetic identities |
| tests/integration/test_staging_smoke.py | P37 | Monkeypatched test phone |
| tests/integration/test_telephony_contract.py | C44,45,46,47,48,57 | Synthetic or deliberately insecure test settings |
| tests/test_voice_stability_offline.py | E796 P2518,2726,2762,2835,2986,3074,3091 | Patched synthetic secret / offline fixtures |
| tests/unit/test_channel_router.py; test_classifier.py | P19; P94 | Normalization and classifier fixtures |
| vladimir_call.py; voice_studio/operator.py; yandex_speechkit.py | E11; E70; E47 | Env/password prompt; personal message and dialable defaults in archived vladimir script removed 1b8fb7b |

Extended source check found bare Russian telephone defaults (old regex recognized '+' only) in ari_agent_v2/v6, call_ami, call_ari_full, call_originate, call_outbound, call_telphin_ari, call_telphin_v6, one_shot_call, fs_ai_agent v1–v8, make_call, call_novofon, vladimir_call, config/settings.yaml, core/esl_client.py and dialable UI placeholder. Removed values, preserved existing archived fail-closed guards; no real calls. Active middleware and explicit v8 staging now require configured caller ID rather than relying on historic number; incompatible with deployment relying on hard-coded caller ID by design. Existing number validation remains. .env.example documents authorized caller setting. Extended scanner now reports bare RU candidates and suffixed backups (12b83b3); 609a593 replaces deleted backup execution test with absence invariant and adds phone regression. No synthetic examples intentionally copied from known legacy targets in inspected test comparisons. Non-reserved test patterns are synthetic by fixture context, not verification of public number ownership. Final re-scan and all legacy CI pending.

## Fetched history: 343 rows (332 review + 11 fixture_candidate)

| Triage class | All rows | Decision |
|---|---:|---|
| Historical test-source fixture candidates | 167 | Grouped by test path/context; exact historic values not all independently certified, further review required |
| Runtime references | 97 | Exact non-test historical source lines inspected; env/token parsing/validation without embedded default |
| Insecure historical defaults | 46 | Exact non-test old blobs contain known unsafe defaults or overlapping regex hits; verify all relevant actual credentials rotated |
| Legacy phone context | 12 | Historical contact/caller literals in old archived agents/scripts; owner history/privacy decision |
| Explicit placeholder | 10 | Historical runbook/example/variable substitution |
| Provider key associated | 5 | Two distinct locations and overlapping regex hits; treat as compromised, revoke/rotate |
| Unverified credential literal associated | 2 | One YC_API_KEY location and overlapping matches; treat as possibly compromised, identify/revoke/rotate |
| Reserved example email | 2 | Example-domain candidates |
| Arithmetic candidate | 1 | Old Campaigns date calculation location; not individually certified |
| Unavailable historic blob | 1 | E_OPERATOR_RUNBOOK blob 53a34557fc38e1d734344f055aa2e2d73b628; fetch failed twice; unresolved |
| Total | 343 | Not a clean history result |

Exact P0 references (values not disclosed):
- `ari_agent_v3.py:24`, blob `cbd160208c9000cfe30f10f54d107813809ceb4b`: provider key pattern, embedded credential assignment, not obvious placeholder.
- `proklimat_agi_dialog.py:16`, blob `c00b3c2b09a0bd2bdbbfd18ee28fd4b3ae5d8e76`: provider key pattern, embedded credential assignment, not obvious placeholder.
- `one_shot_call.py:9`, blob `71ecf973f23b536574744fe62e8874a647b3658c`: non-placeholder YC_API_KEY literal, validity unknown.
- Historical known insecure defaults in .env.example, config/settings.yaml, core/esl_client.py, middleware/auth.py, fs_ai_agent v1–v8, one_shot_call.py, vladimir_call.py. Multiple historical blobs/overlapping matches; not 46 distinct secrets.

Owner action: revoke/rotate exposed/potentially exposed provider credentials without validating against live providers; verify old ESL/API defaults were never retained in deployment or are rotated; review provider/billing logs; decide coordinated history rewrite/branch/release/fork handling and privacy obligations. Removing HEAD does not undo public exposure. No history alteration, no live verification performed here. Current code gate and fresh scan required, historic test candidates and missing source not silently cleared. Row-level redacted CSV (474 rows) delivered with report, retains scope/path/line/blob/class/decision and no candidate values.

## Dependencies

Both downloaded CI archives: pip_audit installed=false, not_run (no verified offline database); npm audit offline cached_report_unverified_freshness, exit 0, counts all zero. Not a current vulnerability clearance. Existing pip check/build/lockfile validation retained. Owner-scoped offline limitation or approved current advisory check required. No real network/CRM/telephony invocation.
