# Voice stability: controlled release gate

Status: OFFLINE ONLY. Do not deploy or merge into main without owner approval.

## Verified baseline
- Offline CI run 49185260670: 39 tests, including ordered 100,000 PCM frames (32 MB), 100 interruption cycles and 100 worker teardowns.
- CI run 49185433083: diagnostic script syntax and smoke check plus offline suite.
- These results do not establish SIP delivery, provider balance, or audible latency.

## Gate A — Identify live system (read-only)
Run `bash scripts/diagnose_voice_host.sh` from an independently copied, reviewed script on each relevant server. Do not pull or switch the production checkout.
Record recognized entrypoint, service state, PID, revision, dirty checkout count, CPU throttling, memory events and local listeners.
Confirm provider account status, payment balance, credentials and quota separately in the provider consoles.
Do not paste tokens, raw customer transcripts or environment files.
If actual agent is a legacy ari_agent or fs_ai_agent script, map its audio path before proposing any deployment. The core/ middleware fixes cannot be assumed to reach it.

## Gate B — Integration and staging
- Confirm event routing: originate -> answer -> handler start -> inbound PCM -> provider -> outbound FIFO -> hangup.
- Verify FIFO creation and reader ownership. Verify provider response protocol, sample rate, interruption semantics and residual queued audio.
- Exercise disconnected provider, bad authentication, quota/balance failure, abrupt hangup, long silence and transfer with a test endpoint.
- Test the CRM completion path with mocks; confirm technical failures do not change deal stage.
- Prove single-worker circuit persistence and failure handling. A failed disk write can leave stale durable state; startup must not silently resume after unresolved storage failure.
- Keep production campaigns disabled during testing. Use only consenting test recipients and an approved test budget.

## Gate C — Backup and rollback
Record live unit names, exact revision and configuration locations; store backups securely without exposing credentials. Back up SQLite using its backup API, not an inconsistent copy of an active WAL database. Verify restore to an isolated path.
Prepare an isolated release directory, pinned dependencies, approved deployment commands and a tested rollback to the identified prior revision.
No production service changes until owner approves this concrete plan.

## Gate D — Controlled calls
Start with 5 internal calls; inspect recordings only with authorization. Expand to 25 and then 100 controlled calls only after the previous group passes.
Targets (provisional): P95 speech-end to audible response <=1500 ms; local interruption <=250 ms; P95 local queue wait <=100 ms; no unexplained dropped audio, crashes or duplicate calls. Measure actual audible latency separately from provider audio arrival. Record sample counts and all technical failures.
Run an 8-hour staging soak before campaign rollout. Stop immediately for repeat technical failures, unexpected customer calls, billing anomalies or incorrect offers.

## Gate E — Release
Owner approves deployment, rollback, commercial scripts, consent/opt-out handling and provider spending.
Roll out gradually; observe latency, failure rate, CPU throttling, CRM state, and call spend.
No live customer calls have been performed as part of this branch.

## Known blockers
- No verified SSH access in this session; active server/agent unknown.
- Middleware call-start and FIFO wiring have not been demonstrated end-to-end.
- Cloud balances and quotas unknown.
- Legacy agents may bypass the new safeguards.
- Durable circuit state is single-worker; persistence failures and restart need additional safeguards.
- CRM/API integration-specific tests remain outstanding.
