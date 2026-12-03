"""iga_tool command line.

    task build-warehouse                           1. HR App -> identity warehouse
    task correlate                                 2. SaaS accounts -> identities
    task reconcile [--apply] [--fail-write E:ACT]  3. enforce access policies
    identities                                     show the identity warehouse
    orphans                                        show accounts no identity owns
    tag ACCOUNT_ID --type service|privileged --owner EMPLOYEE_ID --reason TEXT
    audit [--run-id RUN_ID]                        show the audit log
    schedules                                      show scheduled tasks declared by connectors
"""

from __future__ import annotations

import argparse

from .audit import AuditLog, read_events, utc_now
from .warehouse import APP, IdentityWarehouse, TagError
from .models import ACTION_KINDS, TAG_TYPES
from .validate import ValidationError
from .tasks import (
    EXIT_OK, EXIT_REJECTED, Settings, build_warehouse, correlate_accounts, err, new_run_id, reconcile,
)


def cmd_task(args: argparse.Namespace, s: Settings) -> int:
    if args.task == "build-warehouse":
        return build_warehouse(s)
    if args.task == "correlate":
        return correlate_accounts(s)
    return reconcile(s, args.apply, args.fail_write)


def cmd_identities(args: argparse.Namespace, s: Settings) -> int:
    wh = IdentityWarehouse(s.warehouse)
    print(f"Warehouse built: {wh.data['last_built_at'] or 'never'}   correlated: {wh.data['last_correlated_at'] or 'never'}")
    print(f"\n{'EMPLOYEE':<9}{'STATUS':<10}{'DEPARTMENT':<12}{'IN HR':<7}{'ACCOUNT':<10}{'ENABLED':<9}GROUPS")
    for eid, rec in sorted(wh.identities.items()):
        acct = rec["accounts"].get(APP)
        print(f"{eid:<9}{rec['status']:<10}{rec['department']:<12}{'yes' if rec['in_hr'] else 'no':<7}"
              f"{acct['account_id'] if acct else '-':<10}{str(acct['enabled']).lower() if acct else '-':<9}"
              f"{', '.join(acct['groups']) if acct else '-'}")
    return EXIT_OK


def cmd_orphans(args: argparse.Namespace, s: Settings) -> int:
    wh = IdentityWarehouse(s.warehouse)
    print(f"Last correlated: {wh.data['last_correlated_at'] or 'never'}")
    if not wh.unowned:
        print("No SaaS accounts without an HR identity.")
        return EXIT_OK
    print(f"\n{'APP':<10}{'ACCOUNT':<11}{'CLASS':<12}{'EMPLOYEE_ID':<13}{'ENABLED':<9}{'GROUPS':<24}OWNER / REASON")
    for aid, acct in sorted(wh.unowned.items()):
        tag = acct["tag"]
        print(f"{APP:<10}{aid:<11}{wh.classification(aid):<12}{str(acct['employee_id']):<13}"
              f"{str(acct['enabled']).lower():<9}{', '.join(acct['groups']):<24}"
              f"{tag['owner'] + ' / ' + tag['reason'] if tag else '-'}")
    for aid, owner in wh.tags_with_departed_owner():
        err(f"Warning: {aid} is tagged with owner {owner}, who is no longer an active employee.")
    return EXIT_OK


def cmd_tag(args: argparse.Namespace, s: Settings) -> int:
    wh = IdentityWarehouse(s.warehouse)
    audit = AuditLog(s.audit_log, new_run_id(), "tag")
    try:
        tag = wh.tag_account(args.account_id, args.type, args.owner, args.reason, utc_now())
    except TagError as e:
        err(f"Cannot tag: {e}")
        audit.emit("tag_rejected", account_id=args.account_id, error=str(e))
        return EXIT_REJECTED
    wh.save()
    audit.emit("account_tagged", account_id=args.account_id, tag_type=tag["type"],
               owner_employee_id=tag["owner"], reason=tag["reason"])
    print(f"Tagged {args.account_id} as {tag['type']} (owner {tag['owner']}).")
    return EXIT_OK


def cmd_audit(args: argparse.Namespace, s: Settings) -> int:
    for e in read_events(s.audit_log):
        if args.run_id and e["run_id"] != args.run_id:
            continue
        rest = {k: v for k, v in e.items() if k not in ("ts", "run_id", "task", "event")}
        print(f"{e['ts']}  {e['run_id']}  {e['task']:<17} {e['event']:<24} {rest}")
    return EXIT_OK


def cmd_schedules(args: argparse.Namespace, s: Settings) -> int:
    try:
        schedules = s.schedules()
    except ValidationError as e:
        for msg in e.errors:
            err(f"  - {msg}")
        return EXIT_REJECTED
    print(f"{'CONNECTOR':<11}{'TASK':<17}{'CRON':<20}COMMAND")
    for sch in schedules:
        cmd = f"iga_tool task {sch.task}" + (" --apply" if sch.apply else "")
        print(f"{sch.connector:<11}{sch.task:<17}{sch.cron:<20}{cmd}")
    return EXIT_OK


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="iga_tool", description="Identity governance for the HR App and SaaS App.")
    sub = p.add_subparsers(dest="command", required=True)

    tp = sub.add_parser("task", help="run a scheduled task")
    tsub = tp.add_subparsers(dest="task", required=True)
    tsub.add_parser("build-warehouse", help="1. pull identities from the HR App into the warehouse")
    tsub.add_parser("correlate", help="2. correlate SaaS accounts to identities")
    rp = tsub.add_parser("reconcile", help="3. enforce access policies (read-only plan unless --apply)")
    rp.add_argument("--apply", action="store_true", help="write the planned changes to the SaaS App")
    rp.add_argument("--fail-write", metavar="EMPLOYEE_ID:ACTION",
                    help="testing/demo only: fail this one write, e.g. E004:remove_groups")

    sub.add_parser("identities", help="show identities and their accounts")
    sub.add_parser("orphans", help="show SaaS accounts with no HR identity")
    gp = sub.add_parser("tag", help="tag an unowned account as a service or privileged account")
    gp.add_argument("account_id")
    gp.add_argument("--type", required=True, choices=TAG_TYPES)
    gp.add_argument("--owner", required=True, help="active employee accountable for the account")
    gp.add_argument("--reason", required=True)
    ap = sub.add_parser("audit", help="show audit log events")
    ap.add_argument("--run-id")
    sub.add_parser("schedules", help="show scheduled tasks declared in connector definitions")

    args = p.parse_args(argv)
    if getattr(args, "task", None) == "reconcile" and args.fail_write is not None:
        if not args.apply:
            p.error("--fail-write requires --apply")
        eid, sep, kind = args.fail_write.rpartition(":")
        if not sep or not eid or kind not in ACTION_KINDS:
            p.error(f"--fail-write must be EMPLOYEE_ID:ACTION, ACTION one of {', '.join(ACTION_KINDS)}")
        args.fail_write = (eid, kind)
    return args


COMMANDS = {"task": cmd_task, "identities": cmd_identities, "orphans": cmd_orphans, "tag": cmd_tag, "audit": cmd_audit,
            "schedules": cmd_schedules}


def main(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    args = _parse_args(argv)
    return COMMANDS[args.command](args, settings or Settings.from_env())
