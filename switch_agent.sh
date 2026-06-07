#!/bin/bash
TARGET="${1:-v5}"
if [ "$TARGET" = "v5" ]; then
    echo "Switching to v5 (Yandex SpeechKit)..."
    systemctl stop ari-agent 2>/dev/null
    systemctl stop ari-agent-v5 2>/dev/null
    if [ -z "$YC_API_KEY" ]; then
        echo "WARNING: YC_API_KEY not set!"
        echo "Export: export YC_API_KEY=your-key"
        echo "        export YC_FOLDER_ID=your-folder-id"
        exit 1
    fi
    mkdir -p /etc/systemd/system/ari-agent-v5.service.d
    cat > /etc/systemd/system/ari-agent-v5.service.d/override.conf << OVEOF
[Service]
Environment=YC_API_KEY=$YC_API_KEY
Environment=YC_FOLDER_ID=$YC_FOLDER_ID
OVEOF
    systemctl daemon-reload
    systemctl enable ari-agent-v5
    systemctl start ari-agent-v5
    sleep 2
    systemctl status ari-agent-v5 --no-pager
elif [ "$TARGET" = "v4" ]; then
    echo "Switching to v4 (Whisper + Piper)..."
    systemctl stop ari-agent-v5 2>/dev/null
    systemctl enable ari-agent
    systemctl start ari-agent
    sleep 2
    systemctl status ari-agent --no-pager
else
    echo "Usage: $0 [v4|v5]"
fi
