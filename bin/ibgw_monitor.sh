#!/usr/bin/env bash
set -euo pipefail
LOGGER_TAG="ibgw-monitor"
SERVICE_DEFAULT="ibc-gateway.service"
ENV_FILE="/etc/ibgw-monitor.env"
[ -f "$ENV_FILE" ] && set -a && . "$ENV_FILE" && set +a || true

HOST="${IBGW_MON_HOST:-127.0.0.1}"
PORT="${IBGW_MON_PORT:-4001}"
CLIENT_ID="${IBGW_MON_CLIENT_ID:-1999}"
SERVICE_NAME="${IBGW_MON_SERVICE:-$SERVICE_DEFAULT}"
PYTHON="/opt/trade-bridge/venv/bin/python"
CHECKER="/opt/trade-bridge/bin/ibgw_check.py"
TOKEN="${TELEGRAM_BOT_TOKEN:-}"
CHAT_ID="${TELEGRAM_CHAT_ID:-}"

log() { logger -t "$LOGGER_TAG" -- "$*"; }

notify() {
  local msg="$1"
  log "notify: $msg"
  if [ -n "$TOKEN" ] && [ -n "$CHAT_ID" ]; then
    curl -sS -X POST "https://api.telegram.org/bot${TOKEN}/sendMessage" \
      -d chat_id="$CHAT_ID" --data-urlencode text="$msg" >/dev/null || true
  fi
}

is_active() { systemctl is-active --quiet "$SERVICE_NAME"; }
port_listening() { ss -ltn 2>/dev/null | grep -q ":${PORT} "; }
check_api() { "$PYTHON" "$CHECKER" "$HOST" "$PORT" "$CLIENT_ID" 6 || return $?; }
attempt_restart() { systemctl restart "$SERVICE_NAME" || true; }

if ! is_active; then
  notify "${SERVICE_NAME} inactive. Attempting restart..."
  attempt_restart
  sleep 10
  if ! is_active; then
    notify "${SERVICE_NAME} failed to start. Manual intervention may be required (2FA or IBC failure)."
    exit 1
  fi
  notify "${SERVICE_NAME} restarted successfully."
fi

if ! port_listening; then
  notify "${SERVICE_NAME} not listening on ${HOST}:${PORT}. Restarting..."
  attempt_restart
  sleep 10
  if ! port_listening; then
    notify "${SERVICE_NAME} still not listening on ${HOST}:${PORT}. Check VNC login/2FA."
    exit 2
  fi
  notify "${SERVICE_NAME} is now listening on ${HOST}:${PORT}."
fi

CHECK_JSON=$(check_api || true)
if ! echo "$CHECK_JSON" | grep -q '"ok": true'; then
  notify "IB API not ready (first check). Restarting ${SERVICE_NAME}... Details: ${CHECK_JSON}"
  attempt_restart
  sleep 12
  CHECK_JSON=$(check_api || true)
  if ! echo "$CHECK_JSON" | grep -q '"ok": true'; then
    notify "IB API still not ready after restart. Likely requires login/2FA via VNC. Details: ${CHECK_JSON}"
    exit 3
  fi
  notify "IB API is now ready after restart."
fi

log "OK: ${SERVICE_NAME} healthy and API ready on ${HOST}:${PORT}."
exit 0
