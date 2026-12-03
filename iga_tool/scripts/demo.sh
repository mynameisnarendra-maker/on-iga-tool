#!/usr/bin/env bash
# End-to-end demo following the README tests: bootstrap, then joiner/mover/leaver
# with one injected write failure, recovery, no-op rerun, orphans and tagging.
set -u
cd "$(dirname "$0")/../.."
export PYTHONDONTWRITEBYTECODE=1  # no __pycache__ / .pyc files
PY="${PYTHON:-.venv/bin/python}"
source iga_tool/scripts/demo_env.sh
iga() { "$PY" -m iga_tool "$@"; echo ">>> exit code: $?"; echo; }

iga_tool/scripts/stop_apps.sh >/dev/null
iga_tool/scripts/reset_data.sh
iga_tool/scripts/start_apps.sh || exit 1
trap 'iga_tool/scripts/stop_apps.sh >/dev/null' EXIT

echo "=== 0. scheduled tasks declared by connectors"; iga schedules
echo "=== 1. BOOTSTRAP: build identity warehouse from HR"; iga task build-warehouse
echo "=== 2. correlate SaaS accounts"; iga task correlate
echo "=== 3. reconcile (read-only plan)"; iga task reconcile
echo "=== 4. reconcile --apply"; iga task reconcile --apply

echo "=== 5. HR changes: E007 joins, E003 moves Retail -> Finance, E004 leaves"
cp apps/hr_app/scenarios/02_joiner_mover_leaver.json apps/hr_app/seed/employees.json
iga task build-warehouse
echo "=== 6. correlate (warns about E004's stalled offboarding)"; iga task correlate
echo "=== 7. reconcile --apply, failing E003's old-group removal"; iga task reconcile --apply --fail-write E003:remove_groups
echo "=== 8. reconcile --apply again: plans only what is left"; iga task reconcile --apply
echo "=== 9. reconcile --apply again: no-op"; iga task reconcile --apply
echo "=== 10. orphaned accounts"; iga orphans
echo "=== 11. tag acc-0900 as a service account owned by E001"; iga tag acc-0900 --type service --owner E001 --reason "nightly backup job"
echo "=== 12. identity warehouse"; iga identities
