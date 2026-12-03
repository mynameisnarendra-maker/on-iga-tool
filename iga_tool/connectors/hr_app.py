"""HR App connector: reads identities (the source of truth). Read-only by design."""

from __future__ import annotations

from typing import Any

import httpx

from ..idp.workload import TokenSession, WorkloadAuthError
from .base import ConnectorError, detail


class HRConnector:
    READ_SCOPES = ["employees:read"]

    def __init__(self, session: TokenSession):
        self.session = session

    def fetch_identities(self) -> Any:
        try:
            resp = self.session.request("GET", "/employees", self.READ_SCOPES)
        except WorkloadAuthError as e:
            raise ConnectorError(str(e)) from e
        except httpx.HTTPError as e:
            raise ConnectorError(f"hr_app unreachable ({type(e).__name__})") from e
        if resp.status_code != 200:
            raise ConnectorError(f"hr_app returned {resp.status_code}: {detail(resp)}")
        try:
            return resp.json()
        except ValueError as e:
            raise ConnectorError("hr_app returned invalid JSON") from e
