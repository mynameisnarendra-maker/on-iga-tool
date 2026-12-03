"""Scheduled tasks. Schedules are declared in each connector's JSON
(`schedules`), and on Kubernetes each one runs as a CronJob.

1. build-warehouse  HR App -> identity warehouse (identities are the source of truth)
2. correlate        SaaS App accounts -> owning identity, via correlation rules
3. reconcile        enforce access policies: plan, and with --apply push changes

`reconcile` never trusts an earlier task's output: it pulls both apps fresh,
validates everything, rebuilds the warehouse and correlation from that one
snapshot, then plans. Tasks 1 and 2 keep the warehouse current between
reconciles for reporting (orphans, stalled offboarding).

Exit codes: 0 ok, 1 a SaaS write failed, 2 rejected (invalid data, rules or
policy), 3 an app unreachable or refused
authentication. Codes 2 and 3 mean nothing was written to the SaaS app or
the warehouse.
"""

from __future__ import annotations

import os
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx

from .audit import AuditLog, utc_now
from .executor import FAILED, SKIPPED, SUCCEEDED, Outcome, execute
from .connectors.base import ConnectorDefinition, ConnectorError, Schedule, load_definition
from .connectors.correlation import Correlation, correlate, parse_rules
from .connectors.hr_app import HRConnector
from .connectors.saas_app import AccountWriter, FailingSaaSConnector, SaaSConnector
from .warehouse import APP, IdentityWarehouse
from .models import Action, Plan
from .policy.planner import build_plan
from .policy.policy import PolicyViolation, check_plan, load_policy
from .validate import ValidationError, parse_accounts, parse_employees, validate_snapshot

EXIT_OK, EXIT_WRITE_FAILED, EXIT_REJECTED, EXIT_UPSTREAM = 0, 1, 2, 3
PKG = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    connectors_dir: Path
    hr_url: str | None = None  # overrides the connector's base_url when set
    saas_url: str | None = None

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            data_dir=Path(os.environ.get("IGA_DATA_DIR", PKG / "db")),
            connectors_dir=Path(os.environ.get("IGA_CONNECTORS_DIR", PKG / "connectors")),
            hr_url=os.environ.get("IGA_HR_URL"),
            saas_url=os.environ.get("IGA_SAAS_URL"),
        )

    def hr_definition(self) -> ConnectorDefinition:
        return load_definition(self.connectors_dir / "hr_app.json", self.hr_url)

    def saas_definition(self) -> ConnectorDefinition:
        return load_definition(self.connectors_dir / "saas_app.json", self.saas_url)

    def schedules(self) -> list[Schedule]:
        return [*self.hr_definition().schedules, *self.saas_definition().schedules]

    @property
    def warehouse(self) -> Path:
        return self.data_dir / "identity_warehouse.json"

    @property
    def audit_log(self) -> Path:
        return self.data_dir / "audit_log.jsonl"


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]


def err(msg: str) -> None:
    print(msg, file=sys.stderr)


class TaskRun:
    def __init__(self, s: Settings, task: str):
        self.s = s
        self.run_id = new_run_id()
        self.audit = AuditLog(s.audit_log, self.run_id, task)
        print(f"Run {self.run_id} ({task})")

    def reject(self, kind: str, problems: list[str], code: int = EXIT_REJECTED) -> int:
        err(f"\n{kind}; nothing written:")
        for p in problems:
            err(f"  - {p}")
        self.audit.emit("run_rejected", reason=kind, errors=problems)
        self.audit.emit("run_finished", status="rejected" if code == EXIT_REJECTED else "connector_error")
        return code



def fmt(a: Action) -> str:
    groups = f"  [{', '.join(a.groups)}]" if a.groups else ""
    return f"{a.kind:<16} {a.employee_id:<6} {a.account_id or '(new account)'}{groups}"


def _report_unowned(wh: IdentityWarehouse, run: TaskRun) -> None:
    for aid in sorted(wh.unowned):
        run.audit.emit("unowned_account", app=APP, account_id=aid, classification=wh.classification(aid))
    if wh.unowned:
        print(f"\n{APP} accounts with no HR identity (left unchanged) ({len(wh.unowned)}):")
        for aid, acct in sorted(wh.unowned.items()):
            print(f"       {aid:<10} {wh.classification(aid):<10} employee_id={acct['employee_id']} groups={acct['groups']}")
        if any(wh.classification(a) == "orphaned" for a in wh.unowned):
            print("       Tag with: iga_tool tag ACCOUNT_ID --type service|privileged --owner EMPLOYEE_ID --reason ...")
    for aid, owner in wh.tags_with_departed_owner():
        err(f"Warning: {aid} is tagged with owner {owner}, who is no longer an active employee.")


def _print_imported(wh: IdentityWarehouse, events: list[tuple[str, str, list[str]]]) -> None:
    """One line per identity: what HR says now and what changed in this build."""
    change = {}
    for event, eid, fields in events:
        change[eid] = {"identity_created": "new",
                       "identity_updated": "changed: " + ", ".join(fields),
                       "identity_missing_from_hr": "no longer in HR"}[event]
    print(f"\n  {'EMPLOYEE':<9}{'STATUS':<10}{'DEPARTMENT':<12}CHANGE")
    for eid, rec in sorted(wh.identities.items()):
        if rec["in_hr"] or eid in change:
            print(f"  {eid:<9}{rec['status']:<10}{rec['department']:<12}{change.get(eid, '-')}")


def _print_correlated(result: Correlation) -> None:
    if not result.owned:
        return
    print(f"\n  {'EMPLOYEE':<9}{'ACCOUNT':<10}{'ENABLED':<9}{'GROUPS':<20}MATCHED BY")
    for eid, acct in sorted(result.owned.items()):
        print(f"  {eid:<9}{acct.account_id:<10}{str(acct.enabled).lower():<9}"
              f"{', '.join(acct.groups) or '-':<20}{result.matched_by[acct.account_id]}")


# ======================================================= 1. build-warehouse


def build_warehouse(s: Settings) -> int:
    run = TaskRun(s, "build-warehouse")
    try:
        hr_def = s.hr_definition()
    except ValidationError as e:
        return run.reject("Connector definition invalid", e.errors)
    with httpx.Client(timeout=10.0) as http:
        try:
            raw = HRConnector(hr_def.session(http)).fetch_identities()
        except ConnectorError as e:
            return run.reject("Could not read HR App", [str(e)], EXIT_UPSTREAM)
    errors: list[str] = []
    employees = parse_employees(raw, errors)
    if errors:
        return run.reject("HR data rejected", errors)

    wh = IdentityWarehouse(s.warehouse)
    events = wh.build_from_hr(employees, run.run_id, utc_now())
    wh.save()
    for event, eid, changed in events:
        run.audit.emit(event, employee_id=eid, changed_fields=changed)
    counts = {k: sum(e[0] == k for e in events) for k in ("identity_created", "identity_updated", "identity_missing_from_hr")}
    print(f"Identity warehouse: {len(employees)} identities from HR "
          f"({counts['identity_created']} new, {counts['identity_updated']} changed, "
          f"{counts['identity_missing_from_hr']} no longer in HR).")
    _print_imported(wh, events)
    run.audit.emit("run_finished", status="succeeded", identities=len(employees), **counts)
    return EXIT_OK


# ============================================================ 2. correlate


def correlate_accounts(s: Settings) -> int:
    run = TaskRun(s, "correlate")
    try:
        saas_def = s.saas_definition()
        rules = parse_rules(saas_def.raw.get("correlation_rules"))
    except ValidationError as e:
        return run.reject("Connector definition invalid", e.errors)
    wh = IdentityWarehouse(s.warehouse)
    if wh.data["last_built_at"] is None:
        return run.reject("Identity warehouse is empty", ["run `iga_tool task build-warehouse` first"])

    with httpx.Client(timeout=10.0) as http:
        try:
            raw = SaaSConnector(saas_def.session(http)).fetch_accounts()
        except ConnectorError as e:
            return run.reject("Could not read SaaS App", [str(e)], EXIT_UPSTREAM)
    errors: list[str] = []
    accounts = parse_accounts(raw, errors)
    if errors:
        return run.reject("SaaS data rejected", errors)
    try:
        result = correlate(wh.current_identities(), accounts, rules)
    except ValidationError as e:
        return run.reject("Correlation failed", e.errors)

    wh.record_correlation(result, run.run_id, utc_now())
    wh.save()
    print(f"Correlated {len(result.owned)} of {len(accounts)} accounts to identities "
          f"using {len(rules)} rule(s).")
    _print_correlated(result)
    _report_unowned(wh, run)
    stalled = wh.stalled_offboarding()
    for eid in stalled:
        err(f"Warning: {eid} is inactive in HR but their SaaS account is still enabled.")
    run.audit.emit("run_finished", status="succeeded", correlated=len(result.owned),
                   unowned=len(result.unowned), stalled_offboarding=len(stalled))
    return EXIT_OK


# ============================================================ 3. reconcile


def reconcile(s: Settings, apply: bool, fail_write: tuple[str, str] | None = None) -> int:
    run = TaskRun(s, f"reconcile:{'apply' if apply else 'plan'}")

    try:
        hr_def, saas_def = s.hr_definition(), s.saas_definition()
        src = load_policy(saas_def)
        rules = parse_rules(saas_def.raw.get("correlation_rules"))
    except ValidationError as e:
        return run.reject("Connector definition invalid", e.errors)
    run.audit.emit("run_started", policy_version=src.policy.version, policy_sha256=src.sha256)
    print(f"Access policies v{src.policy.version} sha256:{src.sha256[:12]}")

    with httpx.Client(timeout=10.0) as http:
        try:
            hr, saas = HRConnector(hr_def.session(http)), SaaSConnector(saas_def.session(http))
            hr_raw, saas_raw = hr.fetch_identities(), saas.fetch_accounts()
        except ConnectorError as e:
            return run.reject("Could not read applications", [str(e)], EXIT_UPSTREAM)

        try:
            employees, accounts = validate_snapshot(hr_raw, saas_raw, src.policy)
            result = correlate(employees, accounts, rules)
        except ValidationError as e:
            return run.reject("Input rejected", e.errors)

        plan = build_plan(employees, result, src.policy)
        try:
            check_plan(plan, employees, result, src.policy)
        except PolicyViolation as e:
            return run.reject("Plan violates access policies", e.violations)

        now = utc_now()
        wh = IdentityWarehouse(s.warehouse)
        for event, eid, changed in wh.build_from_hr(employees, run.run_id, now):
            run.audit.emit(event, employee_id=eid, changed_fields=changed)
        wh.record_correlation(result, run.run_id, now)
        wh.save()

        for a in plan.actions:
            run.audit.emit("planned", employee_id=a.employee_id, account_id=a.account_id,
                           action=a.kind, groups=list(a.groups))
        _print_plan(plan)
        _report_unowned(wh, run)

        if not apply:
            if plan.actions:
                print("\nRead-only plan. Re-run with --apply to make these changes.")
            run.audit.emit("run_finished", status="planned", planned=len(plan.actions))
            return EXIT_OK
        if not plan.actions:
            run.audit.emit("run_finished", status="no_changes", planned=0)
            return EXIT_OK

        writer: AccountWriter = saas
        if fail_write:
            writer = FailingSaaSConnector(saas, *fail_write)

        def record(o: Outcome) -> None:
            run.audit.emit("outcome", employee_id=o.action.employee_id, account_id=o.action.account_id,
                           action=o.action.kind, groups=list(o.action.groups), result=o.result, error=o.error)

        outcomes = execute(plan, writer, record)

        # Re-read so the warehouse reflects what actually happened in the SaaS App.
        try:
            errors: list[str] = []
            after = parse_accounts(saas.fetch_accounts(), errors)
            if errors:
                raise ValidationError(errors)
            wh.record_correlation(correlate(employees, after, rules), run.run_id, utc_now())
            wh.save()
        except (ConnectorError, ValidationError) as e:
            err(f"Warning: could not refresh accounts after apply ({e}); the next run will.")

    print("\nResults:")
    for o in outcomes:
        print(f"  {o.result.upper():<9} {fmt(o.action)}{'  -- ' + o.error if o.error else ''}")
    counts = {r: sum(o.result == r for o in outcomes) for r in (SUCCEEDED, FAILED, SKIPPED)}
    failed = counts[FAILED] > 0
    run.audit.emit("run_finished", status="failed" if failed else "succeeded", planned=len(plan.actions), **counts)
    print(f"\n{counts[SUCCEEDED]} succeeded, {counts[FAILED]} failed, {counts[SKIPPED]} skipped.")
    if failed:
        err("Some writes failed. Re-run `reconcile --apply`; it re-plans from the current SaaS state.")
        return EXIT_WRITE_FAILED
    return EXIT_OK


def _print_plan(plan: Plan) -> None:
    if plan.actions:
        print(f"\nPlanned changes ({len(plan.actions)}):")
        for i, a in enumerate(plan.actions, 1):
            print(f"  {i:>3}. {fmt(a)}")
    else:
        print("\nNo changes needed: SaaS access matches the access policies.")
