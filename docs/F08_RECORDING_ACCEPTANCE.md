# F08 — аудиобиблиотека, PCM, QC и манифест: отчёт приёмки

Статус: F08a/b/c реализованы; программные CI зелёные; предъявляется владельцу. Ветка dev/voice-scenario-studio. Программный HEAD f60effde80c265ca1e1f1a0f5ccc447ed5dcefae. Документационный push имеет отдельные CI; их результат не наследуется от программной ревизии.

## 1. Коммиты и доказательства

| Срез | SHA | Voice stability offline | Studio frontend |
|---|---|---|---|
| Декодер/QC | d8139e788193d7caad030bac63a682c16ae4a1aa | покрыт последующими gates | покрыт последующими gates |
| PyAV pin | f1d491ab9da6d956eed8bfb35fe2c498f3818ca6 | покрыт последующими gates | покрыт последующими gates |
| Decoder/QC tests | f4e1b8b13f0956526feb6b7c8d733bd428e7d73a | первоначальный Windows import defect | исправлен ниже |
| Пакетный импорт | 327642ceea870ac086ceac318023162c0e843198 | [49585281377](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49585281377) success | [49585281357](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49585281357) success |
| Миграция 7 | 61599360d43c44d6d0cb35591509fddaa9ad8b05 | покрыта backend gate | покрыта backend gate |
| PCM storage/manifest | b4859d712434cebe4cd58073b7c02fd98cb909d8 | покрыт backend gate | покрыт backend gate |
| API | 900f2ebc28b17740bbf46dbad24f773e9af31ca2 | покрыт backend gate | покрыт backend gate |
| Startup recovery/error codes | 1706b135c861a605ec2bbbb209490ef79b1f2f19 | покрыт backend gate | покрыт backend gate |
| F07 migration regression | 360eed382d881cc5fda651d26382919d49d2919c | [49586481441](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49586481441) success | [49586481578](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49586481578) success |
| F08a backend gate | 873185428d215990125c2422cf473ae6376f3fee | [49586575714](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49586575714) success | [49586575784](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49586575784) success |
| UI error messages | 6e6ea437d5256986ef6db3d2d3e4b9f8a557c512 | покрыт UI gate | покрыт UI gate |
| UI components | 17d801838bb753d4bf559cc6a7e1b6f4c60bdede | покрыт UI gate | покрыт UI gate |
| F08b UI gate | 4202039c5c2f97b0524d90f85dac5ee490446064 | [49588219903](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49588219903) success | [49588219767](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49588219767) success |
| F08c capture/QC/partial manifest | 42cdfb1ea41e1b510e2d6431878070be6d2f5857 | [49588298733](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49588298733) success | [49588298743](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49588298743) success |
| F08c full manifest | f60effde80c265ca1e1f1a0f5ccc447ed5dcefae | [49589501005](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49589501005) success | [49589500852](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49589500852) success |

Gate conclusions above checked via GitHub Actions for the cited acceptance revisions; intermediate revisions without individual run IDs are not asserted independently green. Voice stability offline is the workflow referred to as main CI, not a merge into main. Owner reports Windows local 131 F tests passed at 360eed3, and 22 F08 cases passed at 8731854 (17 decoder/QC + 5 storage/API); owner accepted F08a. No independent local Windows execution by report author.

## 2. Backend

- Python 3.12; requirements.txt pins av==16.0.1. PyAV with bundled FFmpeg libraries, explicit version and libavcodec guard, decoder_unavailable if missing/incompatible; no external service or ffmpeg subprocess. Successful Windows/Linux gates include actual decoding. Dependency/library licensing and redistribution audit beyond CI installation remains a deployment responsibility.
- WAV PCM16 and Chromium WebM/Opus decoded into signed PCM16 LE, 8000 Hz, mono. Bounds 20 MiB input, 60 s / 960000 bytes output. Original retained byte-for-byte; derivative in separate immutable pcm_derivatives v7 table, UUID, org, source, SHA-256, bytes, duration, decoder revision and QC. SQL update/delete prohibited. Old migrations preserved; v5->v6 regression explicitly targets v6; v6->v7 backup and repeat initialization tested.
- Dedicated private sibling audio directory. UUID.pcm.tmp -> fsync -> rename -> directory fsync on POSIX -> DB commit. Startup and processing recovery remove unreferenced UUID PCM and temp files under StudioDB writer transaction; committed missing/changed files are not regenerated or silently accepted. Original and PCM checked against stored length and SHA-256. Recovery scope is PCM, not legacy original-file retention/cleanup. Windows ACL and multi-instance operation are not certified.
- API prefix /studio/api/v1: POST /audio/assets/{id}/process, GET /audio/assets/{id}/pcm, GET /audio/assets/{id}/processing, GET /recording/versions/{id}/audio?utterance_id=..., GET /recording/versions/{id}/manifest, POST /recording/versions/{id}/prepare. Existing original/list APIs remain. Mutations use session/CSRF; owner/admin process and prepare, dictor reads own assignment only; cross-org and manager access denied. Raw PCM returned to browser, WAV header added only for playback.
- Manifest uses approved version, graph digest, voice profile, required utterances and text digests, original and derivative IDs/hashes. Latest passed derivative selected per utterance; no silent fallback after integrity error. Canonical JSON digest, readiness requires full coverage, integrity and active consent. missing_clip/changed_clip yield explicit errors (HTTP 409 for clip read); incomplete manifest reports ready=false. Prepare is a computed check, not a persistent publication event. State stays text_approved (backend test); published=false; no live admission.

## 3. QC policy and measurements

Policy f08-v1: format checks, duration <300 ms, RMS <200 or silence ratio >=98% (absolute sample <=128), clipping ratio >=0.5% (absolute sample >=32760), peak <512. Peak and RMS are PCM sample units. Thresholds preliminary, not calibrated for real voices; no semantic ASR or identity check.

Observed on 06-f08-qc-pcm.png from successful final run 49589500852 (UI-rounded ratios):
 
| Metric | Synthetic WAV | Actual Chromium MediaRecorder WebM/Opus (synthetic microphone) |
|---|---:|---:|
| QC | passed | passed |
| PCM duration ms | 500 | 1860 |
| PCM bytes | 8000 | 29760 |
| Peak | 1000 | 30880 |
| RMS | 707.122 | 2790.639 |
| Silence | 10.00% | 79.13% |
| Clipping | 0.00% | 0.00% |

Negative cases in pytest include silence, clipping, short clips, low peak, empty/odd/oversized PCM, bad formats and wrong decoder version. Chromium capture QC can vary between runs; no inference about human speech quality.

## 4. F08b/c browser evidence

AudioQC and AudioManifest components in Recording Studio display processing status, reasons, metrics, hashes, original/PCM playback and missing/changed error messages; owner/admin-only process/prepare. Existing F07 real Chromium capture, re-record, explicit save, original byte equality and denied microphone tests retained. E2E processes actual captured WebM and WAV via real backend, checks playback currentTime and raw PCM hash. Remaining seven utterances use authenticated real upload/process endpoints with identical synthetic WAV fixture; therefore repeated SHA-256 values across those distinct assignments are expected. This proves technical coverage, not spoken-text correspondence. Tests check initial blocked 1/8, then ready=true, published=false, errors=[], all 8 IDs and hashes, stable manifest on repeat GET. No real voices or live calls.

[Final browser artifact 16904266697](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49589500852/artifacts/16904266697), 6792958 bytes, downloaded and inspected. PNG directory test-results/recording-real-browser-cap-135d7-mport-and-denied-permission/.

| PNG | Original dimensions | Observed |
|---|---|---|
| 06-f08-qc-pcm.png | 1440x3801 | WAV and WebM passed, hashes, PCM player, QC metrics |
| 07-f08-manifest.png | 1440x3801 | 1/8, blocked, seven missing_clip notices, not published |
| 08-f08-manifest-ready.png | 1440x3277 | 8/8, ready for further review, hashes, not published |

Visual review of these three desktop screenshots: no critical overflow or overlap observed; long page and repeated hashes make navigation less compact. Not a complete accessibility/mobile review. The E2E attaches QC/manifest JSON; numeric values above were independently read from screenshots, not extracted from JSON. Previous partial E2E archive [16905220230](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49588298743/artifacts/16905220230). Artifacts subject to retention.

## 5. Reproduction and limits

From repository root: python -m pip install -r requirements-test.txt; python -m pytest -q tests/integration/test_f08_pcm.py tests/integration/test_f08_assets.py; python -m pytest --collect-only -q tests/unit tests/integration tests/e2e. Existing Windows CI runs all test_f*.py using absolute paths. From frontend/voice-studio: npm ci; npm run build; npx playwright install --with-deps chromium; npm test. Synthetic microphone in full Chromium, real Studio API, temporary database.

F09 not started. No live/ESL, external STT/TTS, real telephony, publish-offline or call admission changes. F10 publication remains outside F08. Real microphones, real voice consent, semantic match of text, full mobile/accessibility, load, multi-instance and production backup/retention are not certified. Offline preparation does not imply authorization for commercial use. Final owner acceptance pending documentation CI.
