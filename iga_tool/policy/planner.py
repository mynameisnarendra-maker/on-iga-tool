"""Pure planning: (HR employees, SaaS accounts, policy) -> ordered actions.

Which identity owns which account comes from the correlation rules
(connectors/correlation.py). Accounts no identity owns are outside our authority:
reported, never changed.

Desired managed groups: active -> policy[department]; inactive -> none.
Unmanaged groups are never touched.

Ordering, sort key (phase, step, employee_id):
    phase 0, revoke: disable_account, then remove_groups
    phase 1, grant:  create_account, then add_groups, then enable_account
Revoke-before-grant means an interrupted run leaves less access, never more.
Leavers are disabled before groups are pulled (a failed removal still leaves
an unusable account). Movers lose the old group before gaining the new one.
Returning employees are enabled only after their groups are corrected.
"""

from __future__ import annotations

from collections.abc import Iterable

from ..connectors.correlation import Correlation
from ..models import (
    ACTIVE,
    ADD_GROUPS,
    CREATE_ACCOUNT,
    DISABLE_ACCOUNT,
    ENABLE_ACCOUNT,
    REMOVE_GROUPS,
    REVOKE_KINDS,
    Account,
    Action,
    Employee,
    Plan,
    Policy,
)

_STEP = {DISABLE_ACCOUNT: 0, REMOVE_GROUPS: 1, CREATE_ACCOUNT: 0, ADD_GROUPS: 1, ENABLE_ACCOUNT: 2}


def _sort_key(a: Action) -> tuple[int, int, str]:
    return (0 if a.kind in REVOKE_KINDS else 1, _STEP[a.kind], a.employee_id)


def build_plan(employees: Iterable[Employee], correlation: Correlation, policy: Policy) -> Plan:
    actions: list[Action] = []
    for emp in employees:
        acct = correlation.owned.get(emp.employee_id)
        if emp.status == ACTIVE:
            actions += _plan_active(emp, acct, policy)
        elif acct is not None:
            actions += _plan_inactive(emp, acct, policy)

    unowned = sorted(a.account_id for a in correlation.unowned)
    return Plan(tuple(sorted(actions, key=_sort_key)), tuple(unowned))


def _plan_active(emp: Employee, acct: Account | None, policy: Policy) -> list[Action]:
    desired = policy.department_groups[emp.department]  # validated as mapped
    eid = emp.employee_id
    if acct is None:
        return [Action(eid, CREATE_ACCOUNT, None, tuple(sorted(desired)))]

    current = set(acct.groups) & policy.managed_groups
    out: list[Action] = []
    if obsolete := current - desired:
        out.append(Action(eid, REMOVE_GROUPS, acct.account_id, tuple(sorted(obsolete))))
    if missing := desired - current:
        out.append(Action(eid, ADD_GROUPS, acct.account_id, tuple(sorted(missing))))
    if not acct.enabled:
        out.append(Action(eid, ENABLE_ACCOUNT, acct.account_id))
    return out


def _plan_inactive(emp: Employee, acct: Account, policy: Policy) -> list[Action]:
    out: list[Action] = []
    if acct.enabled:
        out.append(Action(emp.employee_id, DISABLE_ACCOUNT, acct.account_id))
    if managed := set(acct.groups) & policy.managed_groups:
        out.append(Action(emp.employee_id, REMOVE_GROUPS, acct.account_id, tuple(sorted(managed))))
    return out
