"""Correlation rules: which identity owns which SaaS account.

Rules live in the target connector's JSON (version-controlled):
    "correlation_rules": [{"name": "...", "account_attribute": "employee_id",
                           "identity_attribute": "employee_id", "match": "exact"}]

Rules are tried in order; the first rule that matches an account wins. Only
exact matching is supported: no case-folding, trimming or fuzzy matching, so
an account is never attributed to the wrong person by a guess. An account
that matches no identity is unowned (reported, never changed). Two accounts
matching one identity is ambiguous and rejects the run.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from ..models import Account, Employee
from ..validate import ValidationError

ACCOUNT_ATTRIBUTES = {"employee_id", "account_id"}
IDENTITY_ATTRIBUTES = {"employee_id"}  # must be unique per identity


@dataclass(frozen=True)
class CorrelationRule:
    name: str
    account_attribute: str
    identity_attribute: str


@dataclass(frozen=True)
class Correlation:
    owned: dict[str, Account]  # employee_id -> account
    matched_by: dict[str, str]  # account_id -> rule name
    unowned: tuple[Account, ...]


def parse_rules(raw: object) -> list[CorrelationRule]:
    errors: list[str] = []
    rules: list[CorrelationRule] = []
    if not isinstance(raw, list) or not raw:
        raise ValidationError(["correlation_rules must be a non-empty list"])
    for i, r in enumerate(raw):
        where = f"correlation_rules[{i}]"
        if not isinstance(r, dict) or set(r) != {"name", "account_attribute", "identity_attribute", "match"}:
            errors.append(f"{where}: needs exactly name, account_attribute, identity_attribute, match")
            continue
        if r["match"] != "exact":
            errors.append(f"{where}: only 'exact' match is supported")
        if r["account_attribute"] not in ACCOUNT_ATTRIBUTES:
            errors.append(f"{where}: account_attribute must be one of {sorted(ACCOUNT_ATTRIBUTES)}")
        if r["identity_attribute"] not in IDENTITY_ATTRIBUTES:
            errors.append(f"{where}: identity_attribute must be one of {sorted(IDENTITY_ATTRIBUTES)}")
        rules.append(CorrelationRule(str(r["name"]), r["account_attribute"], r["identity_attribute"]))
    if errors:
        raise ValidationError(errors)
    return rules


def correlate(identities: Iterable[Employee], accounts: Iterable[Account], rules: list[CorrelationRule]) -> Correlation:
    identities = list(identities)
    indexes = {r.name: {getattr(i, r.identity_attribute): i for i in identities} for r in rules}
    owned: dict[str, Account] = {}
    matched_by: dict[str, str] = {}
    unowned: list[Account] = []
    errors: list[str] = []

    for acct in sorted(accounts, key=lambda a: a.account_id):
        match = None
        for rule in rules:
            value = getattr(acct, rule.account_attribute)
            if value is not None and value in indexes[rule.name]:
                match = (indexes[rule.name][value], rule.name)
                break
        if match is None:
            unowned.append(acct)
            continue
        identity, rule_name = match
        if identity.employee_id in owned:
            errors.append(f"correlation: accounts {owned[identity.employee_id].account_id!r} and "
                          f"{acct.account_id!r} both belong to identity {identity.employee_id!r}")
            continue
        owned[identity.employee_id] = acct
        matched_by[acct.account_id] = rule_name

    if errors:
        raise ValidationError(errors)
    return Correlation(owned, matched_by, tuple(unowned))
