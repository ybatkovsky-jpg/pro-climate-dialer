#!/usr/bin/env bash
# ============================================================================
# Pro Climate AI Dialer v8.0 — Daily metrics aggregation script
# ============================================================================
#
# Cron: Run daily at 23:55 UTC
#   55 23 * * * /opt/ai-caller/deploy/cron/daily_metrics.sh >> /opt/ai-caller/logs/cron.log 2>&1
#
# Aggregates daily call metrics and sends a summary to Telegram.
# ============================================================================

set -euo pipefail

# ── Configuration ──────────────────────────────────────────────────────────
PROJECT_DIR="/opt/ai-caller"
VENV_DIR="${PROJECT_DIR}/venv"
PYTHON="${VENV_DIR}/bin/python"
LOG_DIR="${PROJECT_DIR}/logs"
DB_PATH="${PROJECT_DIR}/db/ai_dialer.db"

# Telegram notification
TELEGRAM_BOT_TOKEN="${TELEGRAM_BOT_TOKEN:-}"
TELEGRAM_CHAT_ID="${TELEGRAM_CHAT_ID:-}"

# API endpoint
API_BASE_URL="${API_BASE_URL:-http://127.0.0.1:8000}"
API_KEY="${API_AUTH_KEY:-}"

# ── Date setup ─────────────────────────────────────────────────────────────
TODAY=$(date -u +"%Y-%m-%d")
YESTERDAY=$(date -u -d "yesterday" +"%Y-%m-%d" 2>/dev/null || date -u -v-1d +"%Y-%m-%d")

LOG_FILE="${LOG_DIR}/daily_metrics.log"
mkdir -p "${LOG_DIR}"

echo "[$(date -u +"%Y-%m-%dT%H:%M:%SZ")] Starting daily metrics for ${TODAY}" >> "${LOG_FILE}"

# ── Fetch metrics from the API ─────────────────────────────────────────────
if [ -n "${API_KEY}" ]; then
    METRICS=$(curl -s -H "X-API-Key: ${API_KEY}" \
        "${API_BASE_URL}/api/metrics/daily?date=${TODAY}" 2>/dev/null || echo "{}")
else
    METRICS=$(curl -s "${API_BASE_URL}/api/health" 2>/dev/null || echo "{}")
    # Fallback: query SQLite directly
    if command -v sqlite3 &>/dev/null && [ -f "${DB_PATH}" ]; then
        METRICS=$(${PYTHON} -c "
import sqlite3, json
conn = sqlite3.connect('${DB_PATH}')
conn.row_factory = sqlite3.Row
c = conn.cursor()
c.execute('''SELECT
    COUNT(*) as total_calls,
    SUM(CASE WHEN status IN ('completed','answered') THEN 1 ELSE 0 END) as answered,
    SUM(CASE WHEN result_state = 'appointment' THEN 1 ELSE 0 END) as appointments,
    SUM(CASE WHEN result_state = 'refusal' THEN 1 ELSE 0 END) as refusals,
    SUM(CASE WHEN result_state = 'callback' THEN 1 ELSE 0 END) as callbacks,
    ROUND(AVG(CASE WHEN duration_sec > 0 THEN duration_sec ELSE NULL END), 1) as avg_duration
FROM calls_history
WHERE created_at >= '${TODAY}T00:00:00' AND created_at <= '${TODAY}T23:59:59'
''')
row = c.fetchone()
print(json.dumps({k: row[k] if row[k] is not None else 0 for k in row.keys()}))
conn.close()
" 2>/dev/null || echo "{}")
    fi
fi

# ── Parse metrics ──────────────────────────────────────────────────────────
TOTAL_CALLS=$(echo "${METRICS}" | ${PYTHON} -c "import sys,json; d=json.load(sys.stdin); print(d.get('total_calls',0))" 2>/dev/null || echo "0")
ANSWERED=$(echo "${METRICS}" | ${PYTHON} -c "import sys,json; d=json.load(sys.stdin); print(d.get('answered_calls',0))" 2>/dev/null || echo "0")
APPOINTMENTS=$(echo "${METRICS}" | ${PYTHON} -c "import sys,json; d=json.load(sys.stdin); print(d.get('appointments',0))" 2>/dev/null || echo "0")
REFUSALS=$(echo "${METRICS}" | ${PYTHON} -c "import sys,json; d=json.load(sys.stdin); print(d.get('refusals',0))" 2>/dev/null || echo "0")
CALLBACKS=$(echo "${METRICS}" | ${PYTHON} -c "import sys,json; d=json.load(sys.stdin); print(d.get('callbacks',0))" 2>/dev/null || echo "0")
AVG_DURATION=$(echo "${METRICS}" | ${PYTHON} -c "import sys,json; d=json.load(sys.stdin); print(d.get('avg_duration_sec',0))" 2>/dev/null || echo "0")

# Calculate answer rate
if [ "${TOTAL_CALLS}" -gt 0 ]; then
    ANSWER_RATE=$(echo "scale=1; ${ANSWERED} * 100 / ${TOTAL_CALLS}" | bc 2>/dev/null || echo "0")
else
    ANSWER_RATE="0"
fi

# ── Format message ─────────────────────────────────────────────────────────
MESSAGE="📊 *Отчёт AI-обзвона* — ${TODAY}

📞 Звонков: ${TOTAL_CALLS}
✅ Дозвонились: ${ANSWERED} (${ANSWER_RATE}%)
📅 Назначено встреч: ${APPOINTMENTS}
❌ Отказов: ${REFUSALS}
🔄 Перезвонов: ${CALLBACKS}
⏱ Среднее время: ${AVG_DURATION} сек"

# ── Send to Telegram ───────────────────────────────────────────────────────
if [ -n "${TELEGRAM_BOT_TOKEN}" ] && [ -n "${TELEGRAM_CHAT_ID}" ]; then
    RESPONSE=$(curl -s -X POST \
        "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" \
        -H "Content-Type: application/json" \
        -d "$(cat <<EOF
{
    "chat_id": "${TELEGRAM_CHAT_ID}",
    "text": $(echo "${MESSAGE}" | ${PYTHON} -c "import sys,json; print(json.dumps(sys.stdin.read()))"),
    "parse_mode": "Markdown"
}
EOF
)" 2>/dev/null || echo "failed")

    if echo "${RESPONSE}" | grep -q '"ok":true'; then
        echo "[$(date -u +"%Y-%m-%dT%H:%M:%SZ")] Telegram notification sent successfully" >> "${LOG_FILE}"
    else
        echo "[$(date -u +"%Y-%m-%dT%H:%M:%SZ")] Telegram notification failed: ${RESPONSE}" >> "${LOG_FILE}"
    fi
else
    echo "[$(date -u +"%Y-%m-%dT%H:%M:%SZ")] Telegram not configured — skipping notification" >> "${LOG_FILE}"
    echo "${MESSAGE}" >> "${LOG_FILE}"
fi

# ── Cleanup old logs (keep 30 days) ───────────────────────────────────────
find "${LOG_DIR}" -name "*.log" -mtime +30 -delete 2>/dev/null || true

echo "[$(date -u +"%Y-%m-%dT%H:%M:%SZ")] Daily metrics completed for ${TODAY}" >> "${LOG_FILE}"
