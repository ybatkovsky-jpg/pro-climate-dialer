# A05 — recording permissions and persistent alerts

- Live recording is POSIX-only. Middleware startup requires an absolute,
  non-symlinked FreeSWITCH-safe RECORD_DIR with exactly mode 0700; missing
  directory is created, existing public directory is rejected rather than
  silently chmodded. Non-POSIX startup explicitly refuses live recording.
- Before uuid_record start reserve the UUID-named file exclusively at 0600;
  no overwrite or alternate path. Finalized WAV must be a regular, nonlinked
  0600 file in a 0700 directory and PCM16 with all declared frames present.
  No path is published on recording failure. Known start/stop ACK is required
  for middleware; the separate smoke can rely on correlated remote terminal
  event plus final file validation. The v8 staging input scratch recording also
  uses the private directory (STAGING_RECORD_DIR) and requires start ACK.
- FreeSWITCH must be able to write the pre-created private file under the
  configured service identity; verify actual UID/filesystem on the isolated
  stand. Do not solve ownership by making directories/files public. Provision
  the default path before entering systemd's filesystem sandbox, or configure
  the sandbox's writable paths consistently with RECORD_DIR. No real FS write
  or live audio was tested.
- ENOSPC is recorded as start:ENOSPC or stop:ENOSPC; other errors retain operation and exception class. Errors starting/stopping optional middleware recording do not overwrite
  commercial outcomes or schedule repeat calls. Actual transport loss remains
  an independent technical failure. Unconfirmed recordings may remain private
  orphan files for operator review; no automatic deletion/retry.
- recording_health stores total and consecutive failures separately from
  outbound_circuit. Migration backfills from saved call rows. A SQLite trigger
  updates counters in the same transaction as the first insert of a call
  result, including technically failed calls. Duplicate results do not increment
  counters. Startup restores counts, three consecutive errors logs an alert
  without pausing outbound. Healthy recording resets only consecutive count.
  Storage degradation is visible as recording_storage_error and does not
  change technical circuit reason. A recorded filesystem path is not a
  Bitrix24 upload confirmation; actual delivery remains C02.
