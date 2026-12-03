#!/usr/bin/env bash
# Reset HR employees and SaaS App users to their initial state, and clear iga_tool's warehouse + audit log (iga_tool/db/).
# Both apps use their seed files directly:
#   HR App   reads  apps/hr_app/seed/employees.json   (edit it / copy a scenario over it)
#   SaaS App writes apps/saas_app/seed/users.json     (changed by iga_tool via the SaaS API)
set -eu
cd "$(dirname "$0")/../.."
cp apps/hr_app/scenarios/01_bootstrap.json apps/hr_app/seed/employees.json
cp apps/saas_app/scenarios/01_initial_users.json apps/saas_app/seed/users.json
rm -rf iga_tool/db
mkdir -p iga_tool/db
echo "Data reset: HR employees (01_bootstrap.json) and SaaS users (01_initial_users.json) restored; iga_tool/db cleared"
