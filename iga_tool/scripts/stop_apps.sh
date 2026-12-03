#!/usr/bin/env bash
# Stop the apps started by start_apps.sh and wait until they have exited (ports released).
set -u
cd "$(dirname "$0")/../.."
for name in hr_app saas_app; do
  if [ -f "apps/$name/log/$name.pid" ]; then
    pid="$(cat "apps/$name/log/$name.pid")"
    kill "$pid" 2>/dev/null
    for _ in $(seq 1 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
    rm -f "apps/$name/log/$name.pid"
  fi
done
echo "Stopped."
