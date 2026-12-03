# IGA tool: HR App → IGA Tool → SaaS App

## What this tool does

When people join, change teams or leave a company, their access to apps should change too. Doing that by hand is slow, and mistakes can leave former employees with access.

This tool compares HR records with the accounts in an app and corrects the differences:

- **Someone joins:** they get an account with the access their department needs.
- **Someone changes department:** their old access is removed and the new access is added.
- **Someone leaves:** their account is disabled.

By default, it only shows what it would change. It changes nothing until it is told to apply the plan. If the HR data contains errors, it stops without changing anyone's access. Every change is recorded.

For a day-by-day example, see [IGA_IMPLEMENTATION.md](IGA_IMPLEMENTATION.md).

## Technical overview

An identity governance tool that keeps SaaS access in sync with HR records.

- **IGA Tool**: a command-line tool. Its scheduled tasks build an identity warehouse from HR, correlate SaaS accounts to identities, and enforce version-controlled access policies.
  - It shows a read-only plan by default.
  - It changes the SaaS App only with `--apply`.
- **HR App** (`apps/hr_app`): the source of truth for identities. Read-only.
- **SaaS App** (`apps/saas_app`): the application whose access the tool manages.


Each app has its own mock OAuth2 client-credentials token endpoint (`POST /oauth/token`). Everything runs locally; no cloud account or paid service is needed.

![IGA tool architecture](architecture.png)

Where each box lives in the code:

| Diagram | Code |
| --- | --- |
| Scheduled Tasks | `iga_tool/tasks.py`: `build-warehouse`, `correlate`, plus `reconcile` (plan, or `--apply`), which enforces the access policies |
| Connectors (HRMS, SaaS) | `iga_tool/connectors/hr_app.json`, `saas_app.json` and their code; workload tokens from `iga_tool/idp/workload.py` |
| Correlation Rules | `correlation_rules` in `saas_app.json`; `iga_tool/connectors/correlation.py` |
| Access Policies | `access_policies` in `saas_app.json`; `iga_tool/policy/` |
| Audit | `iga_tool/db/audit_log.jsonl` (`iga_tool/audit.py`) |
| Identity warehouse | `iga_tool/db/identity_warehouse.json` (`iga_tool/warehouse.py`) |
| HRMS (read-only `employees` scope) | `apps/hr_app` on :8101 |
| SaaS App (`users`, `groups` scopes) | `apps/saas_app` on :8102 |

## Layout

```text
apps/
  hr_app/     app.py (routes incl. /oauth/token), oauth.py (mock token logic), clients.json
              log/hr_app.log, log/hr_app.pid      app log (startup, requests, errors) and process id (runtime)
              seed/employees.json                 live HR data (served directly; edit it to change HR)
              scenarios/01_bootstrap.json         initial workforce (restored by reset_data.sh)
              scenarios/02_joiner_mover_leaver.json
              scenarios/03_invalid_unmapped_department.json
  saas_app/   app.py, oauth.py, storage.py (atomic writes: only the SaaS App writes), clients.json
              log/saas_app.log, log/saas_app.pid  app log (startup, requests, errors) and process id (runtime)
              seed/users.json                     live SaaS users (iga_tool changes them via the SaaS API)
              scenarios/01_initial_users.json     initial SaaS users (restored by reset_data.sh)
iga_tool/
  cli.py, tasks.py, warehouse.py, executor.py, validate.py, audit.py, models.py, storage.py
  idp/        workload.py: client credentials + scoped, cached token session
  connectors/ hr_app.json, saas_app.json   connection, schedules, correlation rules, access policies
              hr_app.py, saas_app.py, correlation.py, base.py
  policy/     policy.py (parse + independent plan check), planner.py (pure, ordered plan)
  db/         identity_warehouse.json, audit_log.jsonl   (created at runtime)
  scripts/    reset_data.sh, start_apps.sh, stop_apps.sh, demo_env.sh, demo.sh
  tests/      65 automated end-to-end tests
architecture.png   architecture diagram
```

## Where data lives

| Component | Starting data | File in use | Changed by |
| --- | --- | --- | --- |
| HR App | `apps/hr_app/scenarios/01_bootstrap.json` | `apps/hr_app/seed/employees.json` | you, by hand (copy a scenario over it) |
| SaaS App | `apps/saas_app/scenarios/01_initial_users.json` | `apps/saas_app/seed/users.json` | iga_tool, via the SaaS API |
| iga_tool | none | `iga_tool/db/identity_warehouse.json` | iga_tool (rewritten atomically on each save) |
| iga_tool | none | `iga_tool/db/audit_log.jsonl` | iga_tool (only ever appended to) |

Both apps use their `seed/` files directly, so you can open them and watch the data change. The HR App rereads its file on every request, so edits take effect with no restart.

`iga_tool/scripts/reset_data.sh` restores the initial HR employees and SaaS users, and clears `iga_tool/db/`.

---

## 1. Setup (once)

Needs Python 3.12+.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt          # fastapi, uvicorn, httpx, pytest

# Optional: never write __pycache__ / .pyc files for this venv
echo "import sys; sys.dont_write_bytecode = True" > \
  "$(.venv/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')/no_bytecode.pth"
```

In every new terminal, **from the project root**:

```bash
source iga_tool/scripts/demo_env.sh                                  # demo client secrets (see Authentication)
alias iga="PYTHONPATH=$PWD $PWD/.venv/bin/python -m iga_tool"        # absolute paths: works from any folder
```

## 2. Start the apps

```bash
iga_tool/scripts/reset_data.sh                                       # initial HR and SaaS data, empty iga_tool/db
iga_tool/scripts/start_apps.sh
```

```text
Running: HR App http://127.0.0.1:8101/docs   SaaS App http://127.0.0.1:8102/docs
```

- **Stop:** `iga_tool/scripts/stop_apps.sh`. It waits until both ports are free.
- **Logs:** `apps/hr_app/log/hr_app.log` and `apps/saas_app/log/saas_app.log`. Each start appends a `=== <time> starting …` marker, then every request (for example `"POST /oauth/token HTTP/1.1" 200` or `"PATCH /users/acc-0003 HTTP/1.1" 200`) and any errors. Watch them live with `tail -f apps/*/log/*.log`.
- **Already running?** `start_apps.sh` refuses to start if 8101 or 8102 is in use.
- **Start a test from a clean state:** run `iga_tool/scripts/reset_data.sh` again. The apps don't need restarting.

| Exit code | Meaning |
| --- | --- |
| `0` | OK |
| `1` | A SaaS write failed (reported; rerun to recover) |
| `2` | Rejected (invalid data, rules, policy or plan); nothing written |
| `3` | An app was unreachable, or authentication failed; nothing written |

---

## 3. Tests, step by step

### T1. Bootstrap: build the warehouse, correlate, first reconcile

HR holds `01_bootstrap.json`. The SaaS App has accounts for E001, E003, E004 and E006; E006's is disabled. It also has two accounts with no HR owner.

```bash
iga schedules                     # scheduled tasks declared in the connector JSON
iga task build-warehouse          # 1. HR -> identity warehouse
iga task correlate                # 2. SaaS accounts -> identities
iga task reconcile                # 3. read-only plan
iga task reconcile --apply        #    apply it
```

Expected:

```text
Identity warehouse: 6 identities from HR (6 new, 0 changed, 0 no longer in HR).

  EMPLOYEE STATUS    DEPARTMENT  CHANGE
  E001     active    Retail      new
  E002     active    Finance     new
  E003     active    Retail      new
  E004     active    Retail      new
  E005     inactive  Finance     new
  E006     active    Finance     new

Correlated 4 of 6 accounts to identities using 1 rule(s).

  EMPLOYEE ACCOUNT   ENABLED  GROUPS              MATCHED BY
  E001     acc-0001  true     retail, wiki        employee-id-exact
  E003     acc-0002  true     retail, wiki        employee-id-exact
  E004     acc-0003  true     retail, reporting   employee-id-exact
  E006     acc-0004  false    finance             employee-id-exact

saas_app accounts with no HR identity (left unchanged) (2):
       acc-0900   orphaned   employee_id=None groups=['reporting']
       acc-0901   orphaned   employee_id=E999 groups=['admin']

Access policies v1 sha256:5d708866f867
Planned changes (2):
    1. create_account   E002   (new account)  [finance]      # active, had no account
    2. enable_account   E006   acc-0004                      # active, account was disabled
Read-only plan. Re-run with --apply to make these changes.

Results:
  SUCCEEDED create_account   E002   (new account)  [finance]
  SUCCEEDED enable_account   E006   acc-0004
2 succeeded, 0 failed, 0 skipped.
```

Things to check:

- The plan run leaves `apps/saas_app/seed/users.json` unchanged; only `--apply` changes it.
- E005 is inactive and has no account, so nothing is planned for E005.
- `acc-0901` claims `E999`, but no E999 exists in HR. It is orphaned and never changed.

### T2. No-op rerun

```bash
iga task reconcile --apply
```

```text
No changes needed: SaaS access matches the access policies.
```

### T3. Joiner, mover, leaver

`02_joiner_mover_leaver.json` changes three people:

| Employee | Before | After | Case |
| --- | --- | --- | --- |
| E003 | active, Retail | active, **Finance** | mover |
| E004 | **active**, Retail | **inactive**, Retail | leaver |
| E007 | — | **active, Retail** | joiner |

```bash
cp apps/hr_app/scenarios/02_joiner_mover_leaver.json apps/hr_app/seed/employees.json
iga task build-warehouse
iga task correlate
iga task reconcile                # review the plan
iga task reconcile --apply
iga identities
```

Expected:

```text
Identity warehouse: 7 identities from HR (1 new, 2 changed, 0 no longer in HR).

  EMPLOYEE STATUS    DEPARTMENT  CHANGE
  E001     active    Retail      -
  E002     active    Finance     -
  E003     active    Finance     changed: department      # mover
  E004     inactive  Retail      changed: status          # leaver
  E005     inactive  Finance     -
  E006     active    Finance     -
  E007     active    Retail      new                      # joiner

Correlated 5 of 7 accounts to identities using 1 rule(s).

  EMPLOYEE ACCOUNT   ENABLED  GROUPS              MATCHED BY
  E001     acc-0001  true     retail, wiki        employee-id-exact
  E002     acc-0902  true     finance             employee-id-exact
  E003     acc-0002  true     retail, wiki        employee-id-exact
  E004     acc-0003  true     retail, reporting   employee-id-exact
  E006     acc-0004  true     finance             employee-id-exact
...
Warning: E004 is inactive in HR but their SaaS account is still enabled.     # stalled offboarding

Planned changes (5):
    1. disable_account  E004   acc-0003              # leaver: cut access first
    2. remove_groups    E003   acc-0002  [retail]    # mover: old group out...
    3. remove_groups    E004   acc-0003  [retail]    # leaver: managed group removed
    4. create_account   E007   (new account)  [retail]   # joiner
    5. add_groups       E003   acc-0002  [finance]   # mover: ...then new group in
5 succeeded, 0 failed, 0 skipped.

EMPLOYEE STATUS    DEPARTMENT  IN HR  ACCOUNT   ENABLED  GROUPS
E001     active    Retail      yes    acc-0001  true     retail, wiki
E002     active    Finance     yes    acc-0902  true     finance
E003     active    Finance     yes    acc-0002  true     wiki, finance
E004     inactive  Retail      yes    acc-0003  false    reporting
E005     inactive  Finance     yes    -         -        -
E006     active    Finance     yes    acc-0004  true     finance
E007     active    Retail      yes    acc-0903  true     retail
```

Things to check:

- All removals ran before any grant.
- E003 never held `retail` and `finance` at the same time.
- Unmanaged groups (`wiki`, `reporting`) were kept.
- E004 is disabled and has no managed groups.

### T4. Failed write, then recovery

This test needs a fresh start and **the `--fail-write` flag in step 3**. Without that flag, nothing fails and you get the T3 result.

```bash
# 1. Start clean and apply the bootstrap                      -> 2 succeeded
iga_tool/scripts/reset_data.sh
iga task reconcile --apply

# 2. Switch HR to the joiner/mover/leaver data
cp apps/hr_app/scenarios/02_joiner_mover_leaver.json apps/hr_app/seed/employees.json

# 3. Apply, forcing E003's old-group removal to FAIL           -> exit 1
iga task reconcile --apply --fail-write E003:remove_groups

# 4. Apply again (no flag): finishes only what is left         -> exit 0
iga task reconcile --apply

# 5. Apply once more: nothing left to do                       -> exit 0
iga task reconcile --apply
```

Check the exit code after each step with `echo $?`.

Expected:

```text
Results:
  SUCCEEDED disable_account  E004   acc-0003
  FAILED    remove_groups    E003   acc-0002  [retail]  -- injected failure for remove_groups on E003
  SUCCEEDED remove_groups    E004   acc-0003  [retail]
  SUCCEEDED create_account   E007   (new account)  [retail]
  SKIPPED   add_groups       E003   acc-0002  [finance]  -- an earlier action for this employee failed
3 succeeded, 1 failed, 1 skipped.
Some writes failed. Re-run `reconcile --apply`; it re-plans from the current SaaS state.

Planned changes (2):                                            # second run
    1. remove_groups    E003   acc-0002  [retail]
    2. add_groups       E003   acc-0002  [finance]
2 succeeded, 0 failed, 0 skipped.

No changes needed: SaaS access matches the access policies.     # third run
```

What this shows:

- The failure is reported, and the run exits `1`. It is logged as `failed`, never `succeeded`.
- E003's old group couldn't be removed, so E003 was **not** given the new group.
- The other employees still went through.
- The next run re-plans from the saved SaaS state and does only what is left, with no duplicate accounts.

`--fail-write EMPLOYEE_ID:ACTION` works for any action: `disable_account`, `remove_groups`, `create_account`, `add_groups` or `enable_account`. It requires `--apply`. The failure is injected in the SaaS adapter, before the request is sent.

### T5. Invalid input rejects the whole run

`03_invalid_unmapped_department.json` adds E008, an active employee in `Marketing`, a department the policy doesn't map.

```bash
shasum apps/saas_app/seed/users.json
cp apps/hr_app/scenarios/03_invalid_unmapped_department.json apps/hr_app/seed/employees.json
iga task reconcile --apply                                     # exit 2
shasum apps/saas_app/seed/users.json                           # same hash: nothing written
cp apps/hr_app/scenarios/02_joiner_mover_leaver.json apps/hr_app/seed/employees.json   # valid data back
```

```text
Input rejected; nothing written:
  - hr_app: active employee 'E008' has a department not mapped in policy
```

Edit `apps/hr_app/seed/employees.json` by hand to try other invalid inputs. Each exits `2`, writes nothing, and lists every problem at once:

- a duplicate `employee_id`;
- a `status` other than exactly `active` or `inactive`;
- a missing or extra field;
- a non-string ID, or one with surrounding whitespace (`" E001"`).

Invalid SaaS records are rejected the same way. Examples: `"enabled": "yes"`, a duplicate `account_id`, or two accounts with the same `employee_id` (even if that ID is not in HR).

### T6. Orphaned accounts and tagging

```bash
iga orphans
iga tag acc-0900 --type service    --owner E001 --reason "nightly backup job"
iga tag acc-0901 --type privileged --owner E004 --reason "break-glass admin"   # E004 has left: rejected
iga tag acc-0901 --type privileged --owner E002 --reason "break-glass admin"
iga orphans
```

```text
APP       ACCOUNT    CLASS       EMPLOYEE_ID  ENABLED  GROUPS                  OWNER / REASON
saas_app  acc-0900   orphaned    None         true     reporting               -
saas_app  acc-0901   orphaned    E999         true     admin                   -

Tagged acc-0900 as service (owner E001).
Cannot tag: owner 'E004' must be an active employee in HR        # exit 2
Tagged acc-0901 as privileged (owner E002).

APP       ACCOUNT    CLASS       EMPLOYEE_ID  ENABLED  GROUPS                  OWNER / REASON
saas_app  acc-0900   service     None         true     reporting               E001 / nightly backup job
saas_app  acc-0901   privileged  E999         true     admin                   E002 / break-glass admin
```

How tagged accounts are handled:

- Orphaned and tagged accounts are never changed by `reconcile`, because they are outside the tool's authority.
- Tags are stored in the warehouse under the app's name and persist across runs.
- If a tag's owner later leaves, every `correlate` and `orphans` run warns about it.

### T7. Authentication and permissions (curl)

```bash
H=http://127.0.0.1:8101; S=http://127.0.0.1:8102; J='Content-Type: application/json'
tok() { curl -s -X POST "$1/oauth/token" -H "$J" -d "$2" | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])'; }

curl -s -w ' -> %{http_code}\n' $H/employees                                                     # no token
curl -s -w ' -> %{http_code}\n' -X POST $H/oauth/token -H "$J" \
  -d '{"client_id":"iga-tool","client_secret":"wrong","scope":"employees:read"}'                 # wrong secret
curl -s -w ' -> %{http_code}\n' -X POST $H/oauth/token -H "$J" \
  -d "{\"client_id\":\"iga-tool\",\"client_secret\":\"$IGA_HR_CLIENT_SECRET\",\"scope\":\"employees:write\"}"  # beyond grant
HT=$(tok $H "{\"client_id\":\"iga-tool\",\"client_secret\":\"$IGA_HR_CLIENT_SECRET\",\"scope\":\"employees:read\"}")
curl -s -o /dev/null -w 'GET /employees -> %{http_code}\n' $H/employees -H "Authorization: Bearer $HT"     # valid token
curl -s -w ' -> %{http_code}\n' -X POST $H/employees -H "Authorization: Bearer $HT"              # HR has no writes
curl -s -w ' -> %{http_code}\n' $S/users -H "Authorization: Bearer $HT"                          # HR token at SaaS
RT=$(tok $S "{\"client_id\":\"iga-tool\",\"client_secret\":\"$IGA_SAAS_CLIENT_SECRET\",\"scope\":\"users:read\"}")
curl -s -w ' -> %{http_code}\n' -X PATCH $S/users/acc-0003 -H "Authorization: Bearer $RT" -H "$J" -d '{"enabled":false}'  # read token writes
GT=$(tok $S "{\"client_id\":\"iga-tool\",\"client_secret\":\"$IGA_SAAS_CLIENT_SECRET\",\"scope\":\"groups:write\"}")
curl -s -w ' -> %{http_code}\n' -X DELETE $S/users/acc-0901/groups/admin -H "Authorization: Bearer $GT"  # unmanaged group
```

```text
{"detail":"missing bearer token"} -> 401
{"detail":"invalid_client"} -> 401
{"detail":"invalid_scope: ['employees:write']"} -> 400
GET /employees -> 200
{"detail":"Method Not Allowed"} -> 405
{"detail":"invalid or expired token"} -> 401
{"detail":"token lacks required scope(s): ['users:write']"} -> 403
{"detail":"client 'iga-tool' may not manage group(s) ['admin']"} -> 403
```

You can also try every endpoint in the browser at <http://127.0.0.1:8101/docs> and <http://127.0.0.1:8102/docs>.

### T8. Audit log

```bash
iga audit                       # every event
iga audit --run-id <RUN_ID>     # one run (each command prints its run id first)
```

The trail for the failed run in T4. Planned actions and actual outcomes are separate events:

```text
reconcile:apply   run_started   {'policy_version': 1, 'policy_sha256': '5d708866…'}
reconcile:apply   planned       {'action': 'disable_account', 'employee_id': 'E004', 'account_id': 'acc-0003', ...}
reconcile:apply   planned       {'action': 'remove_groups',   'employee_id': 'E003', 'groups': ['retail'], ...}
...
reconcile:apply   outcome       {'action': 'disable_account', 'employee_id': 'E004', 'result': 'succeeded', ...}
reconcile:apply   outcome       {'action': 'remove_groups',   'employee_id': 'E003', 'result': 'failed',
                                 'error': 'injected failure for remove_groups on E003', ...}
reconcile:apply   outcome       {'action': 'add_groups',      'employee_id': 'E003', 'result': 'skipped', ...}
reconcile:apply   run_finished  {'status': 'failed', 'planned': 5, 'succeeded': 3, 'failed': 1, 'skipped': 1}
```

What each event carries:

- Every event has `ts`, `run_id` and `task`. Planned and outcome events also carry `employee_id`.
- Identity events record the names of fields that changed, never their values.
- The log never contains HR attribute values (department, status), whole HR records, secrets or tokens.
- No action is logged `succeeded` until the SaaS App has confirmed the write.

### T9. Automated tests

```bash
.venv/bin/python -m pytest -v
```

The 65 tests start both apps on free ports, each test with its own temporary data. They cover:

- joiner, mover, leaver and returning-employee flows;
- the no-op rerun, and plan mode never writing;
- 13 invalid-input and 3 invalid-policy cases, each with no writes;
- recovery after a failure, for every action type, with no duplicate accounts;
- tokens, scopes and the group limit; a missing or wrong secret; an unreachable app;
- correlation, orphans and tagging, plus audit content and which policy each run used;
- plan ordering, and determinism under shuffled input.

Assertions also check that forbidden access is absent:

- a mover no longer has the old group;
- a leaver is disabled with no managed groups;
- nobody holds both `finance` and `retail`.

### Full demo in one command

```bash
iga_tool/scripts/demo.sh
```

It runs T1 to T4, then the orphan report and tagging, with the apps started and stopped automatically. It exits `0`; the single `exit code: 1` inside is the deliberate injected failure.

---

## How it works

### Connectors

There is one JSON file per app in `iga_tool/connectors/`, version-controlled with the code:

- **`connection`:** base URL, `client_id`, the *name* of the environment variable holding the secret, and the scope ceiling. A `client_secret` in the file is rejected.
- **`schedules`:** cron entries (`iga schedules`). On Kubernetes, each becomes a CronJob.
- **`correlation_rules`** (SaaS): exact matches only, tried in order. Two accounts matching one identity rejects the run.
- **`access_policies`** (SaaS):

  ```json
  "access_policies": {
    "version": 1,
    "managed_groups": ["finance", "retail"],
    "department_groups": {"Finance": ["finance"], "Retail": ["retail"]},
    "separation_of_duties": [["finance", "retail"]]
  }
  ```

  Every reconcile run records the policy `version` and the file's SHA-256 in the audit log.

### Scheduled tasks

1. **`build-warehouse`** creates or updates identities from HR and lists them with what changed. Identities are never deleted; anyone missing from HR gets `in_hr: false`.
2. **`correlate`** links SaaS accounts to identities and lists each match with the rule that made it.
   - Accounts with no owner are reported as orphaned, service or privileged, grouped by app name in the warehouse.
   - It also warns about stalled offboarding.
3. **`reconcile`** never trusts earlier task output. It:
   1. re-pulls both apps fresh;
   2. validates everything;
   3. correlates and plans;
   4. re-checks the plan independently against policy;
   5. writes only with `--apply`;
   6. re-reads the SaaS App afterwards, so the warehouse reflects what actually happened.

### Rules

| HR says | SaaS account | Actions |
| --- | --- | --- |
| active | none | `create_account` with the policy groups |
| active | exists | `remove_groups` obsolete → `add_groups` missing → `enable_account` if disabled |
| inactive | exists | `disable_account` → `remove_groups` all managed |
| inactive | none | nothing |
| no identity | exists | report only, never changed |

Access is never inferred:

- Groups come only from `department_groups`.
- Only `managed_groups` are ever added or removed; every other membership is preserved.
- An unmapped department rejects the run rather than getting a default.

### Ordering

Plans are sorted by phase, then step, then employee ID, so they are deterministic. All revocations come before any grant, so an interrupted run leaves *less* access, never more.

| Phase | Steps, in order |
| --- | --- |
| Revoke | `disable_account`, then `remove_groups` |
| Grant | `create_account`, then `add_groups`, then `enable_account` |

- **Leavers** are disabled first, so a failed group removal still leaves an unusable account.
- **Movers** lose the old group before getting the new one.
- **Returning employees** are enabled only after their groups are corrected.

`check_plan` simulates the plan's end state and rejects it (exit 2) if any of these would be true:

- an employee's managed groups differ from the policy;
- a leaver would keep access;
- someone would hold both `finance` and `retail`;
- an action would touch an unowned account or an unmanaged group.

### Writes and failure handling

- **Adapter.** Writes go through a small adapter, `SaaSConnector` in `iga_tool/connectors/saas_app.py`. The adapter calls the local SaaS App API, which saves `apps/saas_app/seed/users.json` atomically (temp file, fsync, rename). I put an API in front of the file so the tool can only reach the data through authenticated, scope-limited calls, as it would with a real SaaS app.
- **A failed action** skips that employee's remaining actions. Other employees continue.
- **Every run plans from the current SaaS state,** so the next run finishes whatever is left.
- **No duplicates.** The SaaS App refuses a second account for the same employee (409).

### Authentication in this demo (mock OAuth2 client credentials)

- Each app issues random bearer tokens, valid for 5 minutes and held only in that app's memory. A token from one app means nothing to the other.
- **HR App:** grants `iga-tool` only `employees:read`.
- **SaaS App:** grants user and group scopes, and limits group changes to `finance` and `retail`. Even a bug in the tool can't touch `admin`.
- **iga_tool** requests only the scopes each call needs, never more than the connector's ceiling.
- **Secrets** come from environment variables (`iga_tool/scripts/demo_env.sh`), never from connector files. They are demo values; production design below.

---

## Production notes (not implemented)

### Workload authentication without static credentials (Kubernetes)

The cluster's own service-account token issuer acts as the identity provider:

1. **One ServiceAccount per CronJob.**

   | CronJob | ServiceAccount | Token audience |
   | --- | --- | --- |
   | build-warehouse | `iga-build` | `hr-app` |
   | correlate | `iga-correlate` | `saas-app` |
   | reconcile | `iga-reconcile` | both |

   Set `automountServiceAccountToken: false`, and grant no Kubernetes RBAC roles.
2. **Projected service-account tokens.** The pod mounts one token per app, with `audience: hr-app` or `saas-app` and `expirationSeconds: 600`. The kubelet rotates them, so nothing is stored.
3. **Token exchange.** `iga_tool` sends the token to the app's `/oauth/token` as a client assertion (`client_assertion_type=urn:ietf:params:oauth:client-assertion-type:jwt-bearer`, RFC 7523) instead of a secret.
4. **Validation by the app.** It checks the signature against the cluster's OIDC public keys (JWKS), plus `iss`, `aud`, `exp` and `sub=system:serviceaccount:iga:<sa>`.
5. **Scoped access tokens.** The app maps `sub` to registered scopes and constraints, and issues a 5-minute token. Limited permissions are enforced at four points:
   1. the cluster, which issues tokens only for the pod's own ServiceAccount and audiences;
   2. the token endpoint's scope ceiling;
   3. the connector's scope ceiling;
   4. per-endpoint scope and group checks.

   A NetworkPolicy allows only `iga-*` pods to reach the apps.

**Code impact:**

- `connection.client_secret_env` becomes `token_file`.
- `idp/workload.py` sends the assertion, rereading the token file each time.
- `apps/*/oauth.py` validate the JWT.
- `clients.json` is keyed by ServiceAccount, with no secrets.
- `demo_env.sh` is deleted.

**An external SaaS** uses workload identity federation instead: the SaaS app's identity provider trusts the cluster's OIDC issuer, and the pod exchanges its token there (RFC 8693).

### Deployment

- CronJobs with `concurrencyPolicy: Forbid`, so only one reconciler runs at a time.
- Non-root, with a read-only root filesystem.
- Connector JSON shipped as a ConfigMap via GitOps, so every policy change is reviewed and versioned.
- `iga_tool/db/` on a PersistentVolume; the audit log shipped to a SIEM.

### Safe rollout

1. Run `reconcile` plan-only for one to two weeks and review the diffs.
2. Enable `--apply` for one department, revocations first.
3. Add a blast-radius guard that refuses to apply if a run would disable more than N accounts.

### Detecting stalled offboarding

Alert when any of these happens:

- `correlate` warns that an inactive employee still has an enabled account;
- the same employee gets repeated `failed` outcomes;
- no successful `reconcile` finishes within the schedule interval.

### Recovery without restoring revoked access

Never restore SaaS data from a backup, because that brings revoked access back. Fix the HR record or the policy, with the change reviewed and versioned, then re-run `reconcile`. It converges from the current state.

### Stakeholder decision needed before rollout

The blast-radius threshold, and who may approve overriding it.

### Known limitation

If `apps/hr_app/seed/employees.json` is not valid JSON, the HR App returns a server error. The tool then exits `3` ("could not read") rather than `2`. Either way nothing is written.

---

## Submission notes

- **Time spent:** about 4–5 hours in total: 0.5 hours reading the exercise thoroughly, 0.5 hours on architecture, and 3 hours for  developing the tool, 0.5-1 hour for testing
- **Left unfinished:** All required items are covered. Not built: real workload authentication (the demo uses mock OAuth2 with demo secrets), the blast-radius guard, and Kubernetes manifests. Known gap: a corrupt (non-JSON) HR file exits `3` instead of `2`; nothing is written either way. See Production notes.
- **Tools used:** Claude Code as an AI coding assistant. Stack: Python 3.14 (3.12+ works), FastAPI, uvicorn, httpx and pytest.
