"""Access policy engine: parse and plan checks.

Access policies are defined in the target connector's JSON
(connectors/saas_app.json -> "access_policies"), a file kept under version
control. Every reconcile run records the policy version and the file's
SHA-256 in the audit log, so each change can be traced to the exact policy.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ..models import (
    ACTIVE,
    ADD_GROUPS,
    CREATE_ACCOUNT,
    DISABLE_ACCOUNT,
    ENABLE_ACCOUNT,
    REMOVE_GROUPS,
    Employee,
    Plan,
    Policy,
)
from ..connectors.base import ConnectorDefinition
from ..connectors.correlation import Correlation
from ..validate import ValidationError, check_fields, check_group_list, check_string

POLICY_FIELDS = {"version", "managed_groups", "department_groups", "separation_of_duties"}


@dataclass(frozen=True)
class PolicySource:
    policy: Policy
    sha256: str  # of the connector file holding the policy


def load_policy(defn: ConnectorDefinition) -> PolicySource:
    errors: list[str] = []
    if "access_policies" not in defn.raw:
        raise ValidationError([f"connector {defn.name}: no access_policies defined"])
    policy = _parse(defn.raw["access_policies"], errors)
    if errors or policy is None:
        raise ValidationError(errors)
    return PolicySource(policy, defn.sha256)


def _parse(data: Any, errors: list[str]) -> Policy | None:
    if not check_fields(data, POLICY_FIELDS, "access_policies", errors):
        return None
    version = data["version"]
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        errors.append("access_policies: version must be a positive integer")
    managed = data["managed_groups"]
    if not check_group_list(managed, "managed_groups", "access_policies", errors):
        return None
    if not managed:
        errors.append("access_policies: managed_groups must not be empty")
        return None
    managed_set = frozenset(managed)

    sod: list[frozenset[str]] = []
    raw_sod = data["separation_of_duties"]
    if not isinstance(raw_sod, list):
        errors.append("access_policies: separation_of_duties must be a list of group lists")
    else:
        for i, combo in enumerate(raw_sod):
            where = f"access_policies.separation_of_duties[{i}]"
            if check_group_list(combo, "entry", where, errors):
                if len(combo) < 2:
                    errors.append(f"{where}: needs at least two groups")
                elif not set(combo) <= managed_set:
                    errors.append(f"{where}: groups {sorted(set(combo) - managed_set)} are not managed")
                else:
                    sod.append(frozenset(combo))

    mapping = data["department_groups"]
    dept_groups: dict[str, frozenset[str]] = {}
    if not isinstance(mapping, dict):
        errors.append("access_policies: department_groups must map department -> list of groups")
    else:
        for dept, groups in mapping.items():
            where = f"access_policies.department_groups[{dept!r}]"
            if not check_string(dept, "department", where, errors):
                continue
            if not check_group_list(groups, "groups", where, errors):
                continue
            if outside := sorted(set(groups) - managed_set):
                errors.append(f"{where}: groups {outside} are not in managed_groups")
                continue
            if any(combo <= set(groups) for combo in sod):
                errors.append(f"{where}: grants a separation-of-duties conflicting combination")
                continue
            dept_groups[dept] = frozenset(groups)

    if errors:
        return None
    return Policy(version, managed_set, dept_groups, tuple(sod))


class PolicyViolation(Exception):
    def __init__(self, violations: list[str]):
        super().__init__(f"{len(violations)} policy violation(s)")
        self.violations = violations


def check_plan(plan: Plan, employees: Iterable[Employee], correlation: Correlation, policy: Policy) -> None:
    """Independent check of the planner's output (defence in depth).

    Simulates the end state the plan would produce and verifies, for every
    HR employee: managed groups are exactly what policy allows (none if
    inactive), inactive accounts end disabled, nobody ends up with a
    separation-of-duties combination, and no action touches an account that
    HR does not own or a group outside managed_groups.
    """
    violations: list[str] = []
    by_eid = correlation.owned
    owned_ids = {a.account_id for a in by_eid.values()}
    state = {eid: {"enabled": a.enabled, "groups": set(a.groups)} for eid, a in by_eid.items()}

    for act in plan.actions:
        if act.account_id is not None and act.account_id not in owned_ids:
            violations.append(f"{act.kind} targets account {act.account_id!r} not owned by an HR identity")
        if outside := set(act.groups) - policy.managed_groups:
            violations.append(f"{act.kind} for {act.employee_id} touches unmanaged groups {sorted(outside)}")
        s = state.setdefault(act.employee_id, {"enabled": False, "groups": set()})
        if act.kind == CREATE_ACCOUNT:
            s["enabled"], s["groups"] = True, set(act.groups)
        elif act.kind == ENABLE_ACCOUNT:
            s["enabled"] = True
        elif act.kind == DISABLE_ACCOUNT:
            s["enabled"] = False
        elif act.kind == ADD_GROUPS:
            s["groups"] |= set(act.groups)
        elif act.kind == REMOVE_GROUPS:
            s["groups"] -= set(act.groups)

    for emp in employees:
        s = state.get(emp.employee_id)
        if s is None:
            if emp.status == ACTIVE:
                violations.append(f"{emp.employee_id}: active employee would have no account")
            continue
        managed = s["groups"] & policy.managed_groups
        if emp.status == ACTIVE:
            allowed = policy.department_groups[emp.department]
            if managed != allowed or not s["enabled"]:
                violations.append(f"{emp.employee_id}: end state does not match policy")
        else:
            if managed or s["enabled"]:
                violations.append(f"{emp.employee_id}: inactive employee would keep access")
        for combo in policy.separation_of_duties:
            if combo <= managed:
                violations.append(f"{emp.employee_id}: would hold conflicting groups {sorted(combo)}")

    if violations:
        raise PolicyViolation(violations)
