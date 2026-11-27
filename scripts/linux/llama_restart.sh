#!/usr/bin/env bash
# Restart the 27B llama-server (dsh-llama.service) and wait until it answers.
# Usage: ~/dev/SWGAI/scripts/linux/llama_restart.sh
set -euo pipefail

URL="http://127.0.0.1:8080/health"
TIMEOUT=300   # seconds; loading the 27B onto two GPUs can take a while

echo "Restarting dsh-llama.service..."
systemctl --user restart dsh-llama.service

echo -n "Waiting for llama-server on :8080"
for ((i=0; i<TIMEOUT; i+=2)); do
    if ! systemctl --user is-active --quiet dsh-llama.service; then
        echo; echo "❌ dsh-llama.service stopped. Last log lines:"
        journalctl --user -u dsh-llama.service -n 30 --no-pager
        exit 1
    fi
    if curl -sf "$URL" 2>/dev/null | grep -q '"ok"'; then
        echo; echo "✅ llama-server is up (${i}s)."
        nvidia-smi --query-gpu=index,name,memory.used,memory.total --format=csv,noheader
        exit 0
    fi
    echo -n "."; sleep 2
done

echo; echo "❌ Not ready after ${TIMEOUT}s. Last log lines:"
journalctl --user -u dsh-llama.service -n 30 --no-pager
exit 1
