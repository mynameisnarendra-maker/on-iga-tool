# IGA implementation: the first five days

This is the story of an administrator's first five days running the IGA tool. Each day covers one or more scenarios, with the commands to run and what happened.

| Day | Scenarios |
| --- | --- |
| [Day 1](#day-1-who-owns-what) | Import identities, correlate accounts, find and tag orphaned accounts, first reconcile, no-op rerun |
| [Day 2](#day-2-one-joins-one-moves-one-leaves) | Joiner, mover, leaver |
| [Day 3](#day-3-a-write-fails) | Returning employee, employee missing from HR, failed write and recovery |
| [Day 4](#day-4-bad-data-from-hr) | Invalid HR data |
| [Day 5](#day-5-audit-access-limits-and-an-outage) | Audit, access limits, app outage |

The tool runs three tasks, in this order:

1. **`build-warehouse`** imports identities from the HRMS.
2. **`correlate`** works out which identity owns which SaaS account.
3. **`reconcile`** compares access with policy. It only shows a plan unless you add `--apply`.

The policy is simple: Retail employees get the `retail` group, and Finance employees get `finance`. The tool never touches any other group.

**To follow along,** complete [Setup](README.md#1-setup-once) in the README, including the `iga` alias. Then run the days in order from the project root, because each day builds on the one before.

---

## Day 1: Who owns what?

Nobody can say for sure who owns which account in the SaaS app.

```bash
iga_tool/scripts/reset_data.sh
iga_tool/scripts/start_apps.sh
```

### Import identities from the HRMS

```bash
iga task build-warehouse
```

Six identities, E001 to E006, arrive in the warehouse. Five are active. E005 has already left.

### Correlate the SaaS accounts

```bash
iga task correlate
```

The SaaS app has six accounts. The tool matches them by exact employee ID, and four have an owner:

| Account | Owner | Enabled | Groups |
| --- | --- | --- | --- |
| acc-0001 | E001 | yes | retail, wiki |
| acc-0002 | E003 | yes | retail, wiki |
| acc-0003 | E004 | yes | retail, reporting |
| acc-0004 | E006 | **no** | finance |

### Find and tag the orphaned accounts

```bash
iga orphans
```

Two accounts have no owner in HR:

- **acc-0900** has no employee ID.
- **acc-0901** claims to belong to E999, who isn't in HR, and it has `admin` access.

The tool never changes these accounts. The administrator finds out what they are for and gives each one an accountable owner:

```bash
iga tag acc-0900 --type service    --owner E001 --reason "nightly backup job"
iga tag acc-0901 --type privileged --owner E005 --reason "break-glass admin"   # rejected: E005 has left
iga tag acc-0901 --type privileged --owner E004 --reason "break-glass admin"
```

### Reconcile for the first time

```bash
iga task reconcile            # show the plan
iga task reconcile --apply    # make the changes
iga task reconcile --apply    # run it again
```

The plan finds two problems:

| Employee | Problem | Action |
| --- | --- | --- |
| E002 | Active, but has no account | Create an account with `finance` |
| E006 | Active, but the account is disabled | Enable the account |

Both changes succeed. The second `--apply` reports **"No changes needed"**.

---

## Day 2: One joins, one moves, one leaves

Overnight, HR records three changes:

- **Joiner:** E007 starts in Retail.
- **Mover:** E003 moves from Retail to Finance.
- **Leaver:** E004 leaves the company.

### Import and correlate

```bash
cp apps/hr_app/scenarios/02_joiner_mover_leaver.json apps/hr_app/seed/employees.json
iga task build-warehouse
iga task correlate
```

The import picks up all three changes. Correlation gives two warnings, both about E004:

- E004 has left, but their SaaS account is **still enabled**.
- E004 is the owner of the admin account acc-0901, so it needs a new owner.

The administrator hands acc-0901 to E002:

```bash
iga tag acc-0901 --type privileged --owner E002 --reason "break-glass admin"
```

### Reconcile

```bash
iga task reconcile
iga task reconcile --apply
iga identities
```

The tool removes access before it grants any:

| Step | Employee | Action |
| --- | --- | --- |
| 1 | E004, leaver | Disable the account |
| 2 | E003, mover | Remove `retail` |
| 3 | E004, leaver | Remove `retail` |
| 4 | E007, joiner | Create an account with `retail` |
| 5 | E003, mover | Add `finance` |

All five succeed:

| Employee | Result |
| --- | --- |
| E007, joiner | Has a new account with `retail` only |
| E003, mover | Has `finance` instead of `retail`, and never held both. Keeps `wiki`. |
| E004, leaver | Account disabled, `retail` removed. Keeps `reporting`, which the tool doesn't manage. |

---

## Day 3: A write fails

HR changes again:

- **Mover:** E003 goes back to Retail.
- **Returning employee:** E004 is rehired in Retail.
- **Missing from HR:** E007's record disappears from HR.

```bash
cp apps/hr_app/scenarios/01_bootstrap.json apps/hr_app/seed/employees.json
iga task build-warehouse
iga task correlate
```

E007's account, acc-0903, is now **orphaned**. It stays enabled, because an account with no HR record is outside the tool's authority. The administrator must follow this up with HR. If E007 has left, HR should mark them `inactive` rather than delete the record, so that the tool can remove their access.

### The failure

This time the SaaS app fails to remove E003's old group. `--fail-write` simulates that:

```bash
iga task reconcile --apply --fail-write E003:remove_groups    # exit code 1
```

| Employee | Action | Result |
| --- | --- | --- |
| E003 | Remove `finance` | **Failed** |
| E003 | Add `retail` | **Skipped**, because the removal failed |
| E004 | Add `retail` | Succeeded |
| E004 | Enable the account | Succeeded |

E003 still has `finance`, but didn't get `retail` on top of it. E004 wasn't held up by E003's failure.

### The recovery

```bash
iga task reconcile --apply    # finishes E003's two changes
iga task reconcile --apply    # no changes needed
```

The tool plans again from the current state of the SaaS app, so it does only what is left. No duplicate accounts are created.

---

## Day 4: Bad data from HR

### A department with no policy

HR adds E008, an active employee in Marketing. The policy has no rule for Marketing.

```bash
cp apps/hr_app/scenarios/03_invalid_unmapped_department.json apps/hr_app/seed/employees.json
iga task reconcile --apply    # exit code 2
```

```text
Input rejected; nothing written:
  - hr_app: active employee 'E008' has a department not mapped in policy
```

The tool doesn't guess what access E008 should have. It rejects the **whole run**, including valid changes for other employees.

### A duplicate employee ID

HR sends a corrected file, but E001 is now in it twice. To reproduce this, copy the Day 1 file and change `E002` to `E001` in `apps/hr_app/seed/employees.json`:

```bash
cp apps/hr_app/scenarios/01_bootstrap.json apps/hr_app/seed/employees.json
# edit the file: change E002 to E001
iga task reconcile --apply    # exit code 2
```

```text
Input rejected; nothing written:
  - hr_app[1]: duplicate employee_id 'E001'
```

Two SaaS accounts with the same employee ID are rejected in the same way.

### Valid data again

```bash
cp apps/hr_app/scenarios/01_bootstrap.json apps/hr_app/seed/employees.json
iga task reconcile --apply
```

The tool reports **"No changes needed"**. The rejected runs changed nothing in the SaaS app.

---

## Day 5: Audit, access limits and an outage

### What happened on Day 3?

An auditor asks about the failed run. Every command that runs a task prints a run ID, which finds its events:

```bash
iga audit --run-id <RUN_ID>
```

The log keeps what was **planned** separate from what **actually happened**. For E003 it shows:

| Event | Action | Result |
| --- | --- | --- |
| planned | Remove `finance` | |
| planned | Add `retail` | |
| outcome | Remove `finance` | failed |
| outcome | Add `retail` | skipped |

### Could the tool give someone admin access?

No. The SaaS app lets the tool manage only `finance` and `retail`, and refuses a request to change any other group, such as `admin`. The HR app gives it read-only access. The README has [commands to test this](README.md#t7-authentication-and-permissions-curl).

### What if an app is down?

```bash
iga_tool/scripts/stop_apps.sh
iga task reconcile --apply    # exit code 3
```

```text
Could not read applications; nothing written:
  - hr_app: token endpoint unreachable (ConnectError)
```

The tool changes nothing. Once the apps are back, the next run continues as normal.

---

## Summary

| Scenario | What the tool does |
| --- | --- |
| Active employee without an account | Creates one with only the groups in policy |
| Active employee with a disabled account | Corrects the groups, then enables it |
| Mover | Removes the old group, then adds the new one |
| Leaver | Disables the account, then removes its managed groups |
| Leaver without an account | Nothing |
| Account with no HR identity | Reports it and leaves it unchanged |
| Access already matches policy | Nothing |
| A write fails | Reports it, skips that employee's remaining changes, and finishes on the next run |
| Invalid data | Rejects the whole run and writes nothing |
| App unreachable | Stops and writes nothing |
