"""Strict validation of data pulled from the HR and SaaS apps.

All problems are collected and reported together. Any problem rejects the
run before the identity DB or the SaaS app is touched. Nothing is
normalised or guessed; values must match exactly.
"""

from __future__ import annotations

from typing import Any

from .models import ACTIVE, INACTIVE, Account, Employee, Policy

HR_FIELDS = {"employee_id", "status", "department"}
ACCOUNT_FIELDS = {"account_id", "employee_id", "enabled", "groups"}


class ValidationError(Exception):
    def __init__(self, errors: list[str]):
        super().__init__(f"{len(errors)} validation error(s)")
        self.errors = errors


def is_clean_string(value: Any) -> bool:
    return isinstance(value, str) and value != "" and value == value.strip()


def check_fields(rec: Any, expected: set[str], where: str, errors: list[str]) -> bool:
    if not isinstance(rec, dict):
        errors.append(f"{where}: record must be a JSON object")
        return False
    missing = sorted(expected - rec.keys())
    unknown = sorted(rec.keys() - expected)
    if missing:
        errors.append(f"{where}: missing field(s) {missing}")
    if unknown:
        errors.append(f"{where}: unknown field(s) {unknown}")
    return not missing and not unknown


def check_string(value: Any, field: str, where: str, errors: list[str]) -> bool:
    if not is_clean_string(value):
        errors.append(f"{where}: {field} must be a non-empty string without surrounding whitespace")
        return False
    return True


def check_group_list(value: Any, field: str, where: str, errors: list[str]) -> bool:
    if not isinstance(value, list) or not all(is_clean_string(g) for g in value):
        errors.append(f"{where}: {field} must be a list of non-empty strings")
        return False
    if len(set(value)) != len(value):
        errors.append(f"{where}: {field} contains duplicates")
        return False
    return True


def parse_employees(data: Any, errors: list[str]) -> list[Employee]:
    if not isinstance(data, list):
        errors.append("hr_app: response must be a list of employee records")
        return []
    out: list[Employee] = []
    seen: set[str] = set()
    for i, rec in enumerate(data):
        where = f"hr_app[{i}]"
        if not check_fields(rec, HR_FIELDS, where, errors):
            continue
        ok = check_string(rec["employee_id"], "employee_id", where, errors)
        if rec["status"] not in (ACTIVE, INACTIVE):
            errors.append(f"{where}: status must be 'active' or 'inactive'")
            ok = False
        ok = check_string(rec["department"], "department", where, errors) and ok
        if not ok:
            continue
        if rec["employee_id"] in seen:
            errors.append(f"{where}: duplicate employee_id {rec['employee_id']!r}")
            continue
        seen.add(rec["employee_id"])
        out.append(Employee(rec["employee_id"], rec["status"], rec["department"]))
    return out


def parse_accounts(data: Any, errors: list[str]) -> list[Account]:
    if not isinstance(data, list):
        errors.append("saas_app: response must be a list of user records")
        return []
    out: list[Account] = []
    seen_accounts: set[str] = set()
    seen_employees: set[str] = set()
    for i, rec in enumerate(data):
        where = f"saas_app[{i}]"
        if not check_fields(rec, ACCOUNT_FIELDS, where, errors):
            continue
        ok = check_string(rec["account_id"], "account_id", where, errors)
        eid = rec["employee_id"]
        if eid is not None and not is_clean_string(eid):
            errors.append(f"{where}: employee_id must be null or a non-empty string without surrounding whitespace")
            ok = False
        if not isinstance(rec["enabled"], bool):
            errors.append(f"{where}: enabled must be true or false")
            ok = False
        ok = check_group_list(rec["groups"], "groups", where, errors) and ok
        if not ok:
            continue
        if rec["account_id"] in seen_accounts:
            errors.append(f"{where}: duplicate account_id {rec['account_id']!r}")
            continue
        seen_accounts.add(rec["account_id"])
        if eid is not None:  # null = not linked to an employee; several accounts may be
            if eid in seen_employees:
                errors.append(f"{where}: duplicate employee_id {eid!r}")
                continue
            seen_employees.add(eid)
        out.append(Account(rec["account_id"], eid, rec["enabled"], tuple(rec["groups"])))
    return out


def cross_check(
    employees: list[Employee], accounts: list[Account], policy: Policy, errors: list[str]
) -> None:
    for emp in employees:
        if emp.status == ACTIVE and emp.department not in policy.department_groups:
            errors.append(
                # No department value: these messages are also written to the audit log.
                f"hr_app: active employee {emp.employee_id!r} has a department not mapped in policy"
            )
    # "Finance" next to managed "finance" may be the same group in a
    # case-insensitive SaaS. Refuse to guess.
    folded = {g.casefold(): g for g in policy.managed_groups}
    for acct in accounts:
        for g in acct.groups:
            if g not in policy.managed_groups and g.casefold() in folded:
                errors.append(
                    f"saas_app: account {acct.account_id!r} has group {g!r} which differs "
                    f"from managed group {folded[g.casefold()]!r} only by case"
                )


def validate_snapshot(
    hr_data: Any, saas_data: Any, policy: Policy
) -> tuple[list[Employee], list[Account]]:
    errors: list[str] = []
    employees = parse_employees(hr_data, errors)
    accounts = parse_accounts(saas_data, errors)
    cross_check(employees, accounts, policy, errors)
    if errors:
        raise ValidationError(errors)
    return employees, accounts
