"""Workload identity: how the iga_tool workload authenticates to applications.

The workload holds one client_id/client_secret per application (OAuth2
client credentials, simulated). The secret is read from an environment
variable (on Kubernetes, injected from a Secret), never from the repo or a
connector file. For each call the workload asks the application's
/oauth/token endpoint for a short-lived token carrying only the scopes that
call needs, and never more than the connector's declared scope ceiling.
Tokens are cached in memory per scope set and are never logged or stored.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import httpx


class WorkloadAuthError(Exception):
    """The workload could not obtain a token (missing secret, refused, unreachable)."""


@dataclass(frozen=True)
class ClientCredentials:
    client_id: str
    client_secret: str = field(repr=False)

    @classmethod
    def from_env(cls, client_id: str, secret_env: str) -> ClientCredentials:
        secret = os.environ.get(secret_env)
        if not secret:
            raise WorkloadAuthError(f"environment variable {secret_env} (client secret) is not set")
        return cls(client_id, secret)


def _detail(resp: httpx.Response) -> str:
    try:
        return str(resp.json().get("detail", resp.text))
    except ValueError:
        return resp.text[:200]


class TokenSession:
    """Client-credentials tokens + authenticated requests for one application."""

    REFRESH_MARGIN_SECONDS = 30

    def __init__(self, app_name: str, base_url: str, credentials: ClientCredentials,
                 scope_ceiling: Iterable[str], http: httpx.Client):
        self.app_name = app_name
        self.base_url = base_url.rstrip("/")
        self.credentials = credentials
        self.scope_ceiling = frozenset(scope_ceiling)
        self.http = http
        self._cache: dict[str, tuple[str, float]] = {}

    def token(self, scopes: Iterable[str]) -> str:
        wanted = set(scopes)
        if beyond := sorted(wanted - self.scope_ceiling):
            raise WorkloadAuthError(f"{self.app_name}: scope(s) {beyond} exceed the connector's declared scopes")
        key = " ".join(sorted(wanted))
        cached = self._cache.get(key)
        if cached and cached[1] - self.REFRESH_MARGIN_SECONDS > time.monotonic():
            return cached[0]
        try:
            resp = self.http.post(f"{self.base_url}/oauth/token", json={
                "client_id": self.credentials.client_id,
                "client_secret": self.credentials.client_secret,
                "scope": key,
            })
        except httpx.HTTPError as e:
            raise WorkloadAuthError(f"{self.app_name}: token endpoint unreachable ({type(e).__name__})") from e
        if resp.status_code != 200:
            raise WorkloadAuthError(f"{self.app_name}: token request refused ({resp.status_code}): {_detail(resp)}")
        body = resp.json()
        self._cache[key] = (body["access_token"], time.monotonic() + float(body["expires_in"]))
        return body["access_token"]

    def request(self, method: str, path: str, scopes: Iterable[str], json: Any = None) -> httpx.Response:
        """Send with a bearer token. On 401 (e.g. the app restarted), refresh once and retry."""
        scopes = list(scopes)
        for attempt in (1, 2):
            resp = self.http.request(method, f"{self.base_url}{path}", json=json,
                                     headers={"Authorization": f"Bearer {self.token(scopes)}"})
            if resp.status_code == 401 and attempt == 1:
                self._cache.pop(" ".join(sorted(set(scopes))), None)
                continue
            return resp
        raise AssertionError("unreachable")
