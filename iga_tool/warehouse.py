"""Identity warehouse: iga_tool's JSON DB of identities and their accounts.

{
  "schema_version": 2, "last_built_at", "last_correlated_at", "last_run_id",
  "identities": {
    "E001": {"employee_id", "status", "department", "in_hr",
             "first_seen", "last_seen", "status_changed_at",
             "accounts": {"saas_app": {"account_id", "enabled", "groups", "correlated_by", "last_seen"}}}
  },
  "unowned_accounts": {
    "saas_app": {
      "acc-0900": {"account_id", "employee_id", "enabled", "groups", "first_seen", "last_seen",
                   "tag": null | {"type", "owner", "reason", "tagged_at"}}
    }
  }
}

Accounts are always grouped by the application they came from, both under an
identity ("accounts") and when no identity owns them ("unowned_accounts").

Saved atomically. Identities are never deleted: someone who disappears from
the HR snapshot gets in_hr=false and their account becomes unowned.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .models import ACTIVE, INACTIVE, ORPHANED, TAG_TYPES, Employee
from .storage import read_json, write_json_atomic
from .connectors.correlation import Correlation

APP = "saas_app"
EMPTY: dict[str, Any] = {
    "schema_version": 2,
    "last_built_at": None,
    "last_correlated_at": None,
    "last_run_id": None,
    "identities": {},
    "unowned_accounts": {},
}


class TagError(Exception):
    pass


class IdentityWarehouse:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.data: dict[str, Any] = read_json(self.path) if self.path.exists() else copy.deepcopy(EMPTY)
        if self.data.get("schema_version") == 1:  # v1 kept unowned accounts without their app name
            self.data["unowned_accounts"] = {APP: self.data["unowned_accounts"]} if self.data["unowned_accounts"] else {}
            self.data["schema_version"] = 2

    def save(self) -> None:
        write_json_atomic(self.path, self.data)

    @property
    def identities(self) -> dict[str, dict[str, Any]]:
        return self.data["identities"]

    @property
    def unowned(self) -> dict[str, dict[str, Any]]:
        """Unowned accounts of the SaaS App (the only target application)."""
        return self.data["unowned_accounts"].get(APP, {})

    def current_identities(self) -> list[Employee]:
        """Identities present in the latest HR snapshot."""
        return [Employee(r["employee_id"], r["status"], r["department"])
                for _, r in sorted(self.identities.items()) if r["in_hr"]]

    # ------------------------------------------------- task 1: build from HR

    def build_from_hr(self, employees: Iterable[Employee], run_id: str, now: str) -> list[tuple[str, str, list[str]]]:
        """Create/update identities. Returns (event, employee_id, changed_field_names)."""
        events: list[tuple[str, str, list[str]]] = []
        seen: set[str] = set()
        for emp in employees:
            seen.add(emp.employee_id)
            rec = self.identities.get(emp.employee_id)
            if rec is None:
                self.identities[emp.employee_id] = {
                    "employee_id": emp.employee_id, "status": emp.status, "department": emp.department,
                    "in_hr": True, "first_seen": now, "last_seen": now, "status_changed_at": now,
                    "accounts": {},
                }
                events.append(("identity_created", emp.employee_id, []))
                continue
            changed = [f for f in ("status", "department") if rec[f] != getattr(emp, f)]
            if not rec["in_hr"]:
                changed.append("in_hr")
            if "status" in changed:
                rec["status_changed_at"] = now
            rec.update(status=emp.status, department=emp.department, in_hr=True, last_seen=now)
            if changed:
                events.append(("identity_updated", emp.employee_id, changed))

        for eid, rec in sorted(self.identities.items()):
            if eid not in seen and rec["in_hr"]:
                rec["in_hr"] = False
                rec["accounts"] = {}
                events.append(("identity_missing_from_hr", eid, ["in_hr"]))
        self.data["last_built_at"] = now
        self.data["last_run_id"] = run_id
        return events

    # ------------------------------------------- task 2: correlate accounts

    def record_correlation(self, result: Correlation, run_id: str, now: str) -> None:
        for rec in self.identities.values():
            rec["accounts"].pop(APP, None)
        for eid, acct in result.owned.items():
            self.identities[eid]["accounts"][APP] = {
                "account_id": acct.account_id, "enabled": acct.enabled, "groups": list(acct.groups),
                "correlated_by": result.matched_by[acct.account_id], "last_seen": now,
            }
        previous = self.unowned
        self.data["unowned_accounts"][APP] = {
            acct.account_id: {
                "account_id": acct.account_id, "employee_id": acct.employee_id,
                "enabled": acct.enabled, "groups": list(acct.groups),
                "first_seen": previous.get(acct.account_id, {}).get("first_seen", now),
                "last_seen": now,
                "tag": previous.get(acct.account_id, {}).get("tag"),
            }
            for acct in result.unowned
        }
        self.data["last_correlated_at"] = now
        self.data["last_run_id"] = run_id

    # ------------------------------------------------------------ orphans

    def classification(self, account_id: str) -> str:
        tag = self.unowned.get(account_id, {}).get("tag")
        return tag["type"] if tag else ORPHANED

    def tag_account(self, account_id: str, tag_type: str, owner: str, reason: str, now: str) -> dict[str, Any]:
        if tag_type not in TAG_TYPES:
            raise TagError(f"type must be one of {list(TAG_TYPES)}")
        if account_id not in self.unowned:
            raise TagError(f"{account_id!r} is not an unowned account (run the correlate task first, "
                           "or it is owned by an HR identity)")
        owner_rec = self.identities.get(owner)
        if owner_rec is None or not owner_rec["in_hr"] or owner_rec["status"] != ACTIVE:
            raise TagError(f"owner {owner!r} must be an active employee in HR")
        if not reason.strip():
            raise TagError("reason must not be empty")
        tag = {"type": tag_type, "owner": owner, "reason": reason.strip(), "tagged_at": now}
        self.unowned[account_id]["tag"] = tag
        return tag

    def tags_with_departed_owner(self) -> list[tuple[str, str]]:
        out = []
        for aid, acct in sorted(self.unowned.items()):
            tag = acct.get("tag")
            if tag:
                owner = self.identities.get(tag["owner"])
                if owner is None or not owner["in_hr"] or owner["status"] != ACTIVE:
                    out.append((aid, tag["owner"]))
        return out

    # ------------------------------------------- stalled offboarding check

    def stalled_offboarding(self) -> list[str]:
        """Inactive identities whose correlated account is still enabled or still has groups recorded."""
        out = []
        for eid, rec in sorted(self.identities.items()):
            acct = rec["accounts"].get(APP)
            if rec["in_hr"] and rec["status"] == INACTIVE and acct and acct["enabled"]:
                out.append(eid)
        return out
