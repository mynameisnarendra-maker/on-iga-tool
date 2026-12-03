"""Scheduled tasks 1 and 2, correlation rules, orphaned accounts and tagging."""

from __future__ import annotations

import copy

from conftest import SAAS_DEF, acct, hr


def test_build_warehouse_creates_and_updates_identities(env):
    env.write([hr("E1"), hr("E2", status="inactive")], [])
    assert env.build() == 0
    wh = env.warehouse()
    assert sorted(wh["identities"]) == ["E1", "E2"]
    env.write([hr("E1", dept="Finance")], [])
    assert env.build() == 0
    wh = env.warehouse()
    assert wh["identities"]["E1"]["department"] == "Finance"
    assert wh["identities"]["E2"]["in_hr"] is False  # never deleted
    events = [(e["event"], e["employee_id"]) for e in env.audit() if e["event"].startswith("identity_")]
    assert ("identity_updated", "E1") in events and ("identity_missing_from_hr", "E2") in events


def test_build_warehouse_rejects_bad_hr_data(env):
    env.write([hr("E1"), hr("E1")], [])
    assert env.build() == 2
    assert env.warehouse() is None


def test_correlate_requires_a_built_warehouse(env):
    env.write([hr("E1")], [acct("acc-1", "E1")])
    assert env.correlate() == 2


def test_correlate_matches_exactly_and_reports_unowned(env):
    env.write([hr("E1"), hr("E2")], [acct("acc-1", "E1"), acct("acc-2", "e2"), acct("acc-3", None)])
    before = env.saas_sha()
    assert env.build() == 0
    assert env.correlate() == 0
    wh = env.warehouse()
    assert wh["identities"]["E1"]["accounts"]["saas_app"]["correlated_by"] == "employee-id-exact"
    assert wh["identities"]["E2"]["accounts"] == {}  # "e2" is not "E2"
    assert sorted(wh["unowned_accounts"]["saas_app"]) == ["acc-2", "acc-3"]
    assert env.saas_sha() == before  # correlation never writes to the SaaS App


def test_correlate_flags_stalled_offboarding(env, capsys):
    env.write([hr("E1", status="inactive")], [acct("acc-1", "E1", groups=["retail"])])
    assert env.build() == 0
    assert env.correlate() == 0
    assert "E1 is inactive in HR but their SaaS account is still enabled" in capsys.readouterr().err


def test_ambiguous_correlation_rejects(env):
    env.write([hr("E1")], [acct("acc-1", "E1"), acct("acc-2", "E1")])
    assert env.build() == 0
    assert env.correlate() == 2


def test_invalid_correlation_rule_rejects(env):
    d = copy.deepcopy(SAAS_DEF)
    d["correlation_rules"][0]["match"] = "fuzzy"
    env.set_saas_definition(d)
    env.write([hr("E1")], [acct("acc-1", "E1")])
    assert env.build() == 0
    assert env.correlate() == 2


def test_orphaned_accounts_never_changed_by_reconcile(env):
    env.write([hr("E1")], [acct("acc-9", None, groups=["finance", "admin"]), acct("acc-8", "E999", groups=["retail"])])
    assert env.apply() == 0
    by_id = {u["account_id"]: u for u in env.users()}
    assert by_id["acc-9"] == acct("acc-9", None, groups=["finance", "admin"])
    assert by_id["acc-8"] == acct("acc-8", "E999", groups=["retail"])


def test_tag_orphan_as_service_with_active_owner(env, capsys):
    env.write([hr("E1")], [acct("acc-9", None, groups=["reporting"])])
    assert env.build() == 0 and env.correlate() == 0
    assert env.cli("tag", "acc-9", "--type", "service", "--owner", "E1", "--reason", "backup job") == 0
    assert env.warehouse()["unowned_accounts"]["saas_app"]["acc-9"]["tag"]["type"] == "service"
    assert env.apply() == 0  # tag survives later runs
    assert env.warehouse()["unowned_accounts"]["saas_app"]["acc-9"]["tag"]["owner"] == "E1"
    assert env.cli("orphans") == 0
    assert "service" in capsys.readouterr().out


def test_tag_requires_unowned_account_and_active_owner(env):
    env.write([hr("E1"), hr("E2", status="inactive")], [acct("acc-1", "E1"), acct("acc-9", None)])
    assert env.build() == 0 and env.correlate() == 0
    assert env.cli("tag", "acc-9", "--type", "privileged", "--owner", "E2", "--reason", "x") == 2
    assert env.cli("tag", "acc-9", "--type", "privileged", "--owner", "NOPE", "--reason", "x") == 2
    assert env.cli("tag", "acc-1", "--type", "service", "--owner", "E1", "--reason", "x") == 2
    assert env.warehouse()["unowned_accounts"]["saas_app"]["acc-9"]["tag"] is None


def test_warns_when_tag_owner_leaves(env, capsys):
    env.write([hr("E1")], [acct("acc-9", None)])
    assert env.build() == 0 and env.correlate() == 0
    assert env.cli("tag", "acc-9", "--type", "privileged", "--owner", "E1", "--reason", "break-glass") == 0
    env.write([hr("E1", status="inactive")], [acct("acc-9", None)])
    capsys.readouterr()
    assert env.build() == 0 and env.correlate() == 0
    assert "E1, who is no longer an active employee" in capsys.readouterr().err


def test_schedules_listed_from_connector_definitions(env, capsys):
    assert env.cli("schedules") == 0
    out = capsys.readouterr().out
    assert "build-warehouse" in out and "correlate" in out and "reconcile --apply" in out
