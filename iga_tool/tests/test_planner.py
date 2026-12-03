"""Pure planner, correlation and policy-check tests (no apps needed)."""

from __future__ import annotations

import random

import pytest

from iga_tool.connectors.correlation import CorrelationRule, correlate
from iga_tool.models import (
    ADD_GROUPS, CREATE_ACCOUNT, DISABLE_ACCOUNT, ENABLE_ACCOUNT, REMOVE_GROUPS,
    Account, Action, Employee, Plan, Policy,
)
from iga_tool.policy.planner import build_plan
from iga_tool.policy.policy import PolicyViolation, check_plan

POLICY = Policy(
    version=1,
    managed_groups=frozenset({"finance", "retail"}),
    department_groups={"Finance": frozenset({"finance"}), "Retail": frozenset({"retail"})},
    separation_of_duties=(frozenset({"finance", "retail"}),),
)
RULES = [CorrelationRule("employee-id-exact", "employee_id", "employee_id")]


def test_revocations_before_grants_and_step_order():
    employees = [Employee("A", "inactive", "Retail"), Employee("B", "active", "Finance"),
                 Employee("C", "active", "Retail"), Employee("D", "active", "Retail")]
    accounts = [Account("a", "A", True, ("retail",)), Account("b", "B", True, ("retail",)),
                Account("c", "C", False, ())]
    corr = correlate(employees, accounts, RULES)
    plan = build_plan(employees, corr, POLICY)
    assert [(a.kind, a.employee_id) for a in plan.actions] == [
        (DISABLE_ACCOUNT, "A"),
        (REMOVE_GROUPS, "A"),
        (REMOVE_GROUPS, "B"),
        (CREATE_ACCOUNT, "D"),
        (ADD_GROUPS, "B"),
        (ADD_GROUPS, "C"),
        (ENABLE_ACCOUNT, "C"),
    ]
    check_plan(plan, employees, corr, POLICY)


def test_plan_is_deterministic_regardless_of_input_order():
    gen = random.Random(7)
    employees = [Employee(f"E{i}", gen.choice(["active", "inactive"]), gen.choice(["Retail", "Finance"]))
                 for i in range(40)]
    accounts = [Account(f"acc-{i}", f"E{i}", gen.random() < 0.5, tuple(gen.sample(["retail", "finance", "wiki"], 2)))
                for i in range(0, 40, 2)] + [Account("svc", None, True, ("admin",))]
    plans = []
    for seed in range(5):
        r = random.Random(seed)
        r.shuffle(employees)
        r.shuffle(accounts)
        plans.append(build_plan(employees, correlate(employees, accounts, RULES), POLICY))
    assert all(p == plans[0] for p in plans)
    assert plans[0].unowned_account_ids == ("svc",)


def test_check_plan_catches_forbidden_access():
    employees = [Employee("E1", "active", "Retail")]
    corr = correlate(employees, [Account("a1", "E1", True, ())], RULES)
    bad = Plan((Action("E1", ADD_GROUPS, "a1", ("retail",)), Action("E1", ADD_GROUPS, "a1", ("finance",))), ())
    with pytest.raises(PolicyViolation):
        check_plan(bad, employees, corr, POLICY)


def test_check_plan_catches_touching_unowned_account_or_leaver_left_enabled():
    employees = [Employee("E1", "inactive", "Retail")]
    corr = correlate(employees, [Account("a1", "E1", True, ()), Account("svc", None, True, ("retail",))], RULES)
    bad = Plan((Action("E1", REMOVE_GROUPS, "svc", ("retail",)),), ())
    with pytest.raises(PolicyViolation) as exc:
        check_plan(bad, employees, corr, POLICY)
    text = " ".join(exc.value.violations)
    assert "not owned by an HR identity" in text and "would keep access" in text
