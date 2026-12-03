"""SaaS App connector: reads accounts and applies account/group changes.

Every write asks for a token with only the scopes that call needs
(users:write for create/enable/disable, groups:write for memberships).
`FailingSaaSConnector` fails one chosen (employee_id, action) before it is
sent, for failure/recovery tests and demos.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol

import httpx

from ..models import ADD_GROUPS, CREATE_ACCOUNT, DISABLE_ACCOUNT, ENABLE_ACCOUNT, REMOVE_GROUPS
from ..idp.workload import TokenSession, WorkloadAuthError
from .base import ConnectorError, InjectedWriteFailure, WriteError, detail


class AccountWriter(Protocol):
    def create_account(self, employee_id: str, groups: Sequence[str]) -> None: ...
    def set_enabled(self, employee_id: str, account_id: str, enabled: bool) -> None: ...
    def add_groups(self, employee_id: str, account_id: str, groups: Sequence[str]) -> None: ...
    def remove_groups(self, employee_id: str, account_id: str, groups: Sequence[str]) -> None: ...


class SaaSConnector:
    READ_SCOPES = ["users:read"]

    def __init__(self, session: TokenSession):
        self.session = session

    def fetch_accounts(self) -> Any:
        try:
            resp = self.session.request("GET", "/users", self.READ_SCOPES)
        except WorkloadAuthError as e:
            raise ConnectorError(str(e)) from e
        except httpx.HTTPError as e:
            raise ConnectorError(f"saas_app unreachable ({type(e).__name__})") from e
        if resp.status_code != 200:
            raise ConnectorError(f"saas_app returned {resp.status_code}: {detail(resp)}")
        try:
            return resp.json()
        except ValueError as e:
            raise ConnectorError("saas_app returned invalid JSON") from e

    # ---------------------------------------------------------------- writes

    def _write(self, method: str, path: str, scopes: list[str], body: Any = None, ok: int = 200) -> None:
        try:
            resp = self.session.request(method, path, scopes, json=body)
        except WorkloadAuthError as e:
            raise WriteError(str(e)) from e
        except httpx.HTTPError as e:
            # Outcome unknown (e.g. timeout): recorded as failed; the next run
            # re-reads the SaaS app and plans from what actually happened.
            raise WriteError(f"saas_app request failed ({type(e).__name__})") from e
        if resp.status_code != ok:
            raise WriteError(f"saas_app returned {resp.status_code}: {detail(resp)}")

    def create_account(self, employee_id: str, groups: Sequence[str]) -> None:
        scopes = ["users:write"] + (["groups:write"] if groups else [])
        self._write("POST", "/users", scopes, {"employee_id": employee_id, "groups": list(groups)}, ok=201)

    def set_enabled(self, employee_id: str, account_id: str, enabled: bool) -> None:
        self._write("PATCH", f"/users/{account_id}", ["users:write"], {"enabled": enabled})

    def add_groups(self, employee_id: str, account_id: str, groups: Sequence[str]) -> None:
        for g in groups:
            self._write("PUT", f"/users/{account_id}/groups/{g}", ["groups:write"])

    def remove_groups(self, employee_id: str, account_id: str, groups: Sequence[str]) -> None:
        for g in groups:
            self._write("DELETE", f"/users/{account_id}/groups/{g}", ["groups:write"])


class FailingSaaSConnector:
    """Delegates to `inner` but fails one (employee_id, action) before sending it."""

    def __init__(self, inner: AccountWriter, employee_id: str, action_kind: str):
        self.inner = inner
        self.target = (employee_id, action_kind)

    def _check(self, employee_id: str, kind: str) -> None:
        if (employee_id, kind) == self.target:
            raise InjectedWriteFailure(f"injected failure for {kind} on {employee_id}")

    def create_account(self, employee_id: str, groups: Sequence[str]) -> None:
        self._check(employee_id, CREATE_ACCOUNT)
        self.inner.create_account(employee_id, groups)

    def set_enabled(self, employee_id: str, account_id: str, enabled: bool) -> None:
        self._check(employee_id, ENABLE_ACCOUNT if enabled else DISABLE_ACCOUNT)
        self.inner.set_enabled(employee_id, account_id, enabled)

    def add_groups(self, employee_id: str, account_id: str, groups: Sequence[str]) -> None:
        self._check(employee_id, ADD_GROUPS)
        self.inner.add_groups(employee_id, account_id, groups)

    def remove_groups(self, employee_id: str, account_id: str, groups: Sequence[str]) -> None:
        self._check(employee_id, REMOVE_GROUPS)
        self.inner.remove_groups(employee_id, account_id, groups)
