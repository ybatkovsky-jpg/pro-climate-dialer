/**
 * Pro Climate Dialer v8 — UI Application
 *
 * Handles:
 *   - Real-time call status updates
 *   - Queue management
 *   - Statistics display
 *   - Call controls
 */

const API_BASE = '';  // Same origin
const API_KEY = '';   // Set from server or prompt
const REFRESH_INTERVAL = 3000;  // 3 seconds

// ---------------------------------------------------------------------------
// API helpers
// ---------------------------------------------------------------------------
async function apiCall(method, path, body = null) {
    const headers = {
        'Content-Type': 'application/json',
    };
    if (API_KEY) {
        headers['X-API-Key'] = API_KEY;
    }

    const options = { method, headers };
    if (body) {
        options.body = JSON.stringify(body);
    }

    try {
        const resp = await fetch(`${API_BASE}${path}`, options);
        if (!resp.ok) {
            const error = await resp.json().catch(() => ({ detail: resp.statusText }));
            throw new Error(error.detail || resp.statusText);
        }
        return await resp.json();
    } catch (err) {
        console.error(`API ${method} ${path} failed:`, err);
        showNotification(err.message, 'error');
        return null;
    }
}

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------
let refreshTimer = null;

// ---------------------------------------------------------------------------
// UI Updates
// ---------------------------------------------------------------------------
function updateCallStatus(data) {
    const callInfo = document.getElementById('call-info');
    const callControls = document.getElementById('call-controls');

    if (!data || !data.active) {
        callInfo.innerHTML = '<div class="call-info__empty">Нет активных звонков</div>';
        callControls.style.display = 'none';
        return;
    }

    const metrics = data.metrics || {};
    const duration = metrics.duration_s ? formatDuration(metrics.duration_s) : '—';
    const stateMap = {
        'active': '🟢 Разговор',
        'ai_speaking': '🤖 AI говорит',
        'caller_speaking': '👤 Клиент говорит',
        'ringing': '📞 Звоним...',
        'connecting_yandex': '🔄 Подключение...',
        'reprompt': '❓ Переспрос',
        'hanging_up': '📵 Завершение',
    };

    callInfo.innerHTML = `
        <div class="call-info__phone">${metrics.phone || '—'}</div>
        <div class="call-info__state">${stateMap[data.state] || data.state}</div>
        <div class="call-info__details">
            <span>⏱ ${duration}</span>
            <span>🔄 ${metrics.turns || 0} ходов</span>
            <span>📊 ${metrics.outcome || '—'}</span>
        </div>
    `;
    callControls.style.display = 'flex';
}

function updateQueueStatus(data) {
    if (!data) return;

    document.getElementById('queue-pending').textContent = data.pending || 0;
    document.getElementById('queue-scheduled').textContent = data.scheduled || 0;
    document.getElementById('queue-completed').textContent = data.completed || 0;
}

function updateStats(data) {
    if (!data) return;

    document.getElementById('stat-total').textContent = data.total_calls || 0;

    const outcomes = data.outcomes || {};
    document.getElementById('stat-appointments').textContent = outcomes.appointment || 0;
    document.getElementById('stat-callbacks').textContent = outcomes.callback || 0;
    document.getElementById('stat-refusals').textContent = outcomes.refusal || 0;
    document.getElementById('stat-duration').textContent = `${data.avg_duration_s || 0}s`;
    document.getElementById('stat-ttfa').textContent = `${data.avg_ttfa_ms || 0}ms`;
}

function updateServerStatus(connected) {
    const dot = document.getElementById('server-status');
    const text = document.getElementById('server-status-text');

    if (connected) {
        dot.className = 'status-dot status-dot--online';
        text.textContent = 'Подключено';
    } else {
        dot.className = 'status-dot status-dot--offline';
        text.textContent = 'Не подключено';
    }
}

// ---------------------------------------------------------------------------
// Actions
// ---------------------------------------------------------------------------
async function refreshAll() {
    const [callData, queueData, statsData] = await Promise.all([
        apiCall('GET', '/api/call/status'),
        apiCall('GET', '/api/queue'),
        apiCall('GET', '/api/stats'),
    ]);

    updateServerStatus(!!callData || !!queueData);
    updateCallStatus(callData);
    if (queueData) updateQueueStatus(queueData);
    if (statsData) updateStats(statsData);
}

async function addToQueue() {
    const phone = document.getElementById('phone-input').value.trim();
    const scenario = document.getElementById('scenario-select').value;

    if (!phone || phone.length < 10) {
        showNotification('Введите корректный номер телефона', 'warning');
        return;
    }

    const result = await apiCall('POST', '/api/queue/add', {
        phones: [phone],
        scenario: scenario,
        priority: 0,
    });

    if (result) {
        showNotification(`Добавлен: ${phone}`, 'success');
        document.getElementById('phone-input').value = '';
        refreshAll();
    }
}

async function stopCall() {
    const result = await apiCall('POST', '/api/call/stop');
    if (result) {
        showNotification('Звонок завершается...', 'info');
        setTimeout(refreshAll, 1000);
    }
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------
function formatDuration(seconds) {
    const mins = Math.floor(seconds / 60);
    const secs = Math.floor(seconds % 60);
    return `${mins}:${secs.toString().padStart(2, '0')}`;
}

function showNotification(message, type = 'info') {
    const notification = document.createElement('div');
    notification.className = `notification notification--${type}`;
    notification.textContent = message;
    document.body.appendChild(notification);

    setTimeout(() => {
        notification.classList.add('notification--fade');
        setTimeout(() => notification.remove(), 300);
    }, 3000);
}

// ---------------------------------------------------------------------------
// Event listeners
// ---------------------------------------------------------------------------
document.addEventListener('DOMContentLoaded', () => {
    // Buttons
    document.getElementById('btn-add-queue').addEventListener('click', addToQueue);
    document.getElementById('btn-stop-call').addEventListener('click', stopCall);

    // Enter key on phone input
    document.getElementById('phone-input').addEventListener('keypress', (e) => {
        if (e.key === 'Enter') addToQueue();
    });

    // Start refresh loop
    refreshAll();
    refreshTimer = setInterval(refreshAll, REFRESH_INTERVAL);
});

// Cleanup on page unload
window.addEventListener('beforeunload', () => {
    if (refreshTimer) clearInterval(refreshTimer);
});
