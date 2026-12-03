#!/usr/bin/env bash
# Start HR App (:8101) and SaaS App (:8102) in the background. Ports: HR_PORT, SAAS_PORT.
# If you change them, set IGA_HR_URL / IGA_SAAS_URL so iga_tool's connectors follow.
set -eu
cd "$(dirname "$0")/../.."
export PYTHONDONTWRITEBYTECODE=1  # no __pycache__ / .pyc files
PY="${PYTHON:-.venv/bin/python}"
HR_PORT="${HR_PORT:-8101}"; SAAS_PORT="${SAAS_PORT:-8102}"
mkdir -p apps/hr_app/log apps/saas_app/log   # apps/<app>/log/: <app>.log (log) and <app>.pid (process id)
mkdir -p iga_tool/db
for port in "$HR_PORT" "$SAAS_PORT"; do
  if curl -s -o /dev/null "http://127.0.0.1:$port/"; then
    echo "port $port is already in use (apps already running?). Run iga_tool/scripts/stop_apps.sh first."; exit 1
  fi
done
start() {  # name port module -> logs appended to apps/<name>/log/<name>.log (startup, requests, errors)
  log="apps/$1/log/$1.log"
  echo "=== $(date -u +%Y-%m-%dT%H:%M:%SZ) starting $1 on :$2" >> "$log"
  "$PY" -m uvicorn --factory "$3" --host 127.0.0.1 --port "$2" --log-level info >> "$log" 2>&1 &
  echo $! > "apps/$1/log/$1.pid"
}
start hr_app "$HR_PORT" apps.hr_app.app:app_from_env
start saas_app "$SAAS_PORT" apps.saas_app.app:app_from_env
for port in "$HR_PORT" "$SAAS_PORT"; do
  for _ in $(seq 1 50); do curl -sf "http://127.0.0.1:$port/healthz" >/dev/null && break; sleep 0.1; done
  curl -sf "http://127.0.0.1:$port/healthz" >/dev/null || { echo "app on :$port failed to start; see apps/*/log/"; iga_tool/scripts/stop_apps.sh; exit 1; }
done
echo "Running: HR App http://127.0.0.1:$HR_PORT/docs   SaaS App http://127.0.0.1:$SAAS_PORT/docs"
