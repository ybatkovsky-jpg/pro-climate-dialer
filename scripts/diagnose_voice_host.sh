#!/usr/bin/env bash
# Read-only diagnostic snapshot. No network calls, restarts or configuration changes.
# Does not print command-line arguments, environment values, logs or credentials.
set -u
export LC_ALL=C
section() { printf '\n=== %s ===\n' "$1"; }
section "System resources"
date -u '+%Y-%m-%dT%H:%M:%SZ'
uname -sr
uptime
command -v nproc >/dev/null && nproc
command -v free >/dev/null && free -m
df -hP / /opt /tmp 2>/dev/null || true
section "Service status"
if command -v systemctl >/dev/null; then
  for unit in freeswitch.service asterisk.service fs-ai-dialer.service ai-caller.service fs-ai-middleware.service ari-agent.service ari-agent-v5.service; do
    printf '\n--- %s ---\n' "$unit"
    systemctl show "$unit" --no-pager -p LoadState -p ActiveState -p SubState -p MainPID -p NRestarts -p MemoryCurrent -p MemoryMax -p CPUQuotaPerSecUSec -p CPUUsageNSec -p TasksCurrent -p ControlGroup 2>/dev/null || true
    pid="$(systemctl show "$unit" -p MainPID --value 2>/dev/null || true)"
    if [[ "$pid" =~ ^[1-9][0-9]*$ ]] && [[ -d "/proc/$pid" ]]; then
      ps -p "$pid" -o pid,comm,pcpu,rss,nlwp,etime --no-headers 2>/dev/null || true
      # Report only recognized entrypoint filenames, never arbitrary argv.
      while IFS= read -r -d '' arg; do
        base="${arg##*/}"
        if [[ "$base" =~ ^(main\.py|ari_agent(_v[0-9]+)?\.py|fs_ai_agent(_v[0-9]+)?\.py|call_telphin(_v[0-9]+|_ari)?\.py|call_novofon\.py)$ ]]; then
          printf 'recognized_entrypoint=%s\n' "$base"
        elif [[ "$arg" == "middleware.app:app" || "$arg" == "middleware.api:create_app" ]]; then
          printf 'recognized_entrypoint=%s\n' "$arg"
        fi
      done < "/proc/$pid/cmdline"
      cg="$(systemctl show "$unit" -p ControlGroup --value 2>/dev/null || true)"
      if [[ "$cg" == /* && "$cg" != *..* ]]; then
        for metric in cpu.stat cpu.max memory.events memory.current memory.max; do
          file="/sys/fs/cgroup${cg}/$metric"
          if [[ -r "$file" ]]; then printf '%s:\n' "$metric"; cat "$file"; fi
        done
      fi
    fi
  done
fi
section "Repository revision (no remotes)"
for dir in /opt/ai-caller /opt/pro-climate-dialer; do
  if [[ -d "$dir/.git" ]] && command -v git >/dev/null; then
    printf '%s\n' "$dir"
    git -C "$dir" rev-parse --verify HEAD 2>/dev/null || true
    git -C "$dir" status --porcelain --untracked-files=no 2>/dev/null | awk 'END {print "modified_tracked_paths=" NR}'
  fi
done
section "Local listeners (no remote addresses)"
if command -v ss >/dev/null; then
  ss -lntuH 2>/dev/null | awk '{n=split($5,a,":"); p=a[n]; if(p ~ /^(5060|5061|5080|8021|8088|8000|8765)$/) print "protocol=" $1, "port=" p}'
fi
section "Kernel pressure"
for kind in cpu memory io; do
  if [[ -r "/proc/pressure/$kind" ]]; then printf '%s:\n' "$kind"; cat "/proc/pressure/$kind"; fi
done
section "Limitations"
printf '%s\n' 'Provider balances, SIP registration, live audio, and call latency are not verified by this snapshot.' 'Review output before sharing. No changes were made.'
