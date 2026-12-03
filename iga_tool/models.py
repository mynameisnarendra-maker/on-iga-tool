"""Plain data types. No I/O."""

from __future__ import annotations

from dataclasses import dataclass

ACTIVE = "active"
INACTIVE = "inactive"

DISABLE_ACCOUNT = "disable_account"
REMOVE_GROUPS = "remove_groups"
CREATE_ACCOUNT = "create_account"
ADD_GROUPS = "add_groups"
ENABLE_ACCOUNT = "enable_account"

REVOKE_KINDS = (DISABLE_ACCOUNT, REMOVE_GROUPS)
GRANT_KINDS = (CREATE_ACCOUNT, ADD_GROUPS, ENABLE_ACCOUNT)
ACTION_KINDS = REVOKE_KINDS + GRANT_KINDS

# Classification of SaaS accounts that no HR identity owns.
ORPHANED = "orphaned"
SERVICE = "service"
PRIVILEGED = "privileged"
TAG_TYPES = (SERVICE, PRIVILEGED)


@dataclass(frozen=True)
class Employee:
    employee_id: str
    status: str
    department: str


@dataclass(frozen=True)
class Account:
    account_id: str
    employee_id: str | None
    enabled: bool
    groups: tuple[str, ...]


@dataclass(frozen=True)
class Policy:
    version: int
    managed_groups: frozenset[str]
    department_groups: dict[str, frozenset[str]]
    separation_of_duties: tuple[frozenset[str], ...]


@dataclass(frozen=True)
class Action:
    employee_id: str
    kind: str
    account_id: str | None = None  # None only for create_account
    groups: tuple[str, ...] = ()


@dataclass(frozen=True)
class Plan:
    actions: tuple[Action, ...]
    # SaaS accounts with no matching HR identity: never changed, only reported.
    unowned_account_ids: tuple[str, ...]
