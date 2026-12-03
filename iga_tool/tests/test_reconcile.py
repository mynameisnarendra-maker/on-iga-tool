"""Reconcile task end to end: iga_tool against the running HR App and SaaS App."""

from __future__ import annotations

import copy

import pytest

from conftest import MANAGED, POLICY, SAAS_DEF, Env, acct, hr


def assert_matches_policy(env: Env, employees: list[dict]) -> None:
    """Forbidden access is absent: managed groups are exactly what policy allows."""
    accounts = env.by_employee()
    for emp in employees:
        a = accounts.get(emp["employee_id"])
        if emp["status"] == "active":
            assert a is not None and a["enabled"] is True
            assert set(a["groups"]) & MANAGED == set(POLICY["department_groups"][emp["department"]])
        elif a is not None:
            assert a["enabled"] is False
            assert not set(a["groups"]) & MANAGED
    for a in accounts.values():
        assert not {"finance", "retail"} <= set(a["groups"])  # separation of duties


def saas_def_with(**policy_changes) -> dict:
    d = copy.deepcopy(SAAS_DEF)
    d["access_policies"].update(policy_changes)
    return d


# ------------------------------------------------------------- lifecycle


def test_joiner_gets_account_with_only_policy_groups(env):
    env.write([hr("E1", dept="Finance")], [])
    assert env.apply() == 0
    a = env.by_employee()["E1"]
    assert a["enabled"] is True and a["groups"] == ["finance"]
    assert "retail" not in a["groups"]
    ident = env.warehouse()["identities"]["E1"]
    assert ident["accounts"]["saas_app"]["account_id"] == a["account_id"]


def test_mover_loses_old_group_gains_new_keeps_unmanaged(env):
    people = [hr("E1", dept="Finance")]
    env.write(people, [acct("acc-1", "E1", groups=["retail", "wiki"])])
    assert env.apply() == 0
    groups = env.by_employee()["E1"]["groups"]
    assert "retail" not in groups
    assert set(groups) == {"finance", "wiki"}
    assert_matches_policy(env, people)


def test_leaver_disabled_and_managed_groups_removed_unmanaged_kept(env):
    env.write([hr("E1", status="inactive")], [acct("acc-1", "E1", groups=["retail", "reporting"])])
    assert env.apply() == 0
    a = env.by_employee()["E1"]
    assert a["enabled"] is False
    assert not set(a["groups"]) & MANAGED
    assert a["groups"] == ["reporting"]


def test_returning_employee_corrected_then_enabled(env):
    env.write([hr("E1")], [acct("acc-1", "E1", enabled=False, groups=["finance", "wiki"])])
    assert env.apply() == 0
    a = env.by_employee()["E1"]
    assert a["enabled"] is True and set(a["groups"]) == {"retail", "wiki"}


def test_inactive_employee_without_account_needs_no_action(env):
    env.write([hr("E1", status="inactive", dept="Unmapped")], [])
    before = env.saas_sha()
    assert env.apply() == 0
    assert env.saas_sha() == before


def test_unmanaged_memberships_preserved(env):
    people = [hr("E1", dept="Finance"), hr("E2", status="inactive"), hr("E3")]
    env.write(people, [acct("acc-1", "E1", groups=["admin", "retail"]),
                       acct("acc-2", "E2", groups=["admin", "retail"]),
                       acct("acc-3", "E3", enabled=False, groups=["admin"])])
    assert env.apply() == 0
    assert all("admin" in u["groups"] for u in env.users())
    assert_matches_policy(env, people)


# ------------------------------------------------------------- repeatability


def test_rerun_is_a_noop(env):
    env.write([hr("E1", dept="Finance"), hr("E2", status="inactive"), hr("E3")],
              [acct("acc-1", "E1", groups=["retail"]), acct("acc-2", "E2", groups=["retail"])])
    assert env.apply() == 0
    snapshot = env.saas_sha()
    assert env.apply() == 0
    assert env.saas_sha() == snapshot
    assert env.audit()[-1]["status"] == "no_changes"


def test_plan_mode_never_writes_to_saas(env):
    env.write([hr("E1"), hr("E2", status="inactive")], [acct("acc-2", "E2", groups=["retail"])])
    before = env.saas_sha()
    assert env.plan() == 0
    assert env.saas_sha() == before
    assert not [e for e in env.audit() if e["event"] == "outcome"]
    assert [e["action"] for e in env.audit() if e["event"] == "planned"] == [
        "disable_account", "remove_groups", "create_account"]


# ------------------------------------------------------------- invalid input

INVALID = {
    "duplicate hr id": ([hr("E1"), hr("E1", status="inactive")], []),
    "active unmapped department": ([hr("E1", dept="Marketing")], []),
    "unknown status": ([{"employee_id": "E1", "status": "terminated", "department": "Retail"}], []),
    "missing field": ([{"employee_id": "E1", "status": "active"}], []),
    "unknown field": ([dict(hr("E1"), salary=1)], []),
    "padded id": ([hr(" E1")], []),
    "hr not a list": ({"employees": []}, []),
    "two accounts one identity": ([hr("E1")], [acct("acc-1", "E1"), acct("acc-2", "E1")]),
    "duplicate employee id not in hr": ([hr("E1")], [acct("acc-1", "E999"), acct("acc-2", "E999")]),
    "duplicate account id": ([hr("E1")], [acct("acc-1", "E1"), acct("acc-1", None)]),
    "enabled not boolean": ([hr("E1")], [dict(acct("acc-1", "E1"), enabled="true")]),
    "groups not a list": ([hr("E1")], [dict(acct("acc-1", "E1"), groups="retail")]),
    "case-variant managed group": ([hr("E1")], [acct("acc-1", "E1", groups=["Finance"])]),
}


@pytest.mark.parametrize("case", INVALID)
def test_invalid_input_rejects_run_with_no_writes(env, case):
    employees, users = INVALID[case]
    # Include a leaver who *would* be changed, to prove nothing partial happens.
    if isinstance(employees, list):
        employees = employees + [hr("LEAVER", status="inactive")]
    env.write(employees, users + [acct("acc-L", "LEAVER", groups=["retail"])])
    before = env.saas_sha()

    assert env.apply() == 2
    assert env.saas_sha() == before
    assert env.warehouse() is None  # warehouse untouched too
    events = {e["event"] for e in env.audit()}
    assert "run_rejected" in events and not events & {"planned", "outcome"}


@pytest.mark.parametrize("change", [
    {"department_groups": {"Retail": ["retail", "admin"]}},    # unmanaged group
    {"department_groups": {"Retail": ["retail", "finance"]}},  # separation of duties
    {"managed_groups": []},
])
def test_invalid_access_policy_rejects_run(env, change):
    env.set_saas_definition(saas_def_with(**change))
    env.write([hr("E1")], [acct("acc-1", "E1")])
    before = env.saas_sha()
    assert env.apply() == 2
    assert env.saas_sha() == before


def test_audit_records_which_policy_each_run_used(env):
    env.write([hr("E1")], [])
    assert env.plan() == 0
    env.set_saas_definition(saas_def_with(version=2))
    assert env.plan() == 0
    started = [e for e in env.audit() if e["event"] == "run_started"]
    assert [e["policy_version"] for e in started] == [1, 2]
    assert len(started[0]["policy_sha256"]) == 64
    assert started[0]["policy_sha256"] != started[1]["policy_sha256"]


def test_unreachable_app_exits_3_with_no_writes(env):
    from dataclasses import replace

    env.write([hr("E1")], [])
    before = env.saas_sha()
    assert env.cli("task", "reconcile", "--apply", settings=replace(env.settings, hr_url="http://127.0.0.1:9")) == 3
    assert env.saas_sha() == before


# ------------------------------------------------------ failure and recovery


@pytest.mark.parametrize("target", [
    "E1:create_account", "E2:add_groups", "E2:remove_groups",
    "E3:disable_account", "E3:remove_groups", "E4:enable_account",
])
def test_failed_write_reported_then_next_run_recovers(env, target):
    people = [hr("E1", dept="Finance"), hr("E2", dept="Finance"), hr("E3", status="inactive"), hr("E4")]
    env.write(people, [acct("acc-2", "E2", groups=["retail", "wiki"]),
                       acct("acc-3", "E3", groups=["retail", "wiki"]),
                       acct("acc-4", "E4", enabled=False, groups=["finance"])])
    eid, kind = target.split(":")

    assert env.apply("--fail-write", target) == 1

    first = env.audit()[0]["run_id"]
    outcomes = [e for e in env.audit() if e["run_id"] == first and e["event"] == "outcome"]
    assert [(e["employee_id"], e["action"]) for e in outcomes if e["result"] == "failed"] == [(eid, kind)]
    assert not [e for e in outcomes if (e["employee_id"], e["action"]) == (eid, kind) and e["result"] == "succeeded"]
    assert [e for e in env.audit() if e["event"] == "run_finished"][-1]["status"] == "failed"

    if target == "E2:remove_groups":  # mover never holds both groups
        assert "finance" not in env.by_employee()["E2"]["groups"]
    if target == "E3:remove_groups":  # leaver already disabled
        assert env.by_employee()["E3"]["enabled"] is False

    assert env.apply() == 0
    assert_matches_policy(env, people)
    assert sorted(env.by_employee()) == ["E1", "E2", "E3", "E4"]  # by_employee asserts no duplicates
    snapshot = env.saas_sha()
    assert env.apply() == 0
    assert env.saas_sha() == snapshot


def test_fail_write_requires_apply(env):
    with pytest.raises(SystemExit) as exc:
        env.cli("task", "reconcile", "--fail-write", "E1:create_account")
    assert exc.value.code == 2


# ------------------------------------------------------------- audit log


def test_audit_separates_planned_and_outcome_and_leaks_nothing(env):
    env.write([hr("E1", dept="Finance"), hr("E2", status="inactive")], [acct("acc-2", "E2", groups=["retail"])])
    assert env.apply() == 0
    events = env.audit()
    assert len({e["run_id"] for e in events}) == 1
    planned = [e for e in events if e["event"] == "planned"]
    outcomes = [e for e in events if e["event"] == "outcome"]
    assert len(planned) == len(outcomes) == 3
    text = env.settings.audit_log.read_text()
    assert "Finance" not in text and "inactive" not in text  # no HR attribute values
    assert "secret" not in text  # no credentials


def test_rejected_run_does_not_log_department(env):
    env.write([hr("E1", dept="Marketing")], [])
    assert env.apply() == 2
    text = env.settings.audit_log.read_text()
    assert "E1" in text and "Marketing" not in text
