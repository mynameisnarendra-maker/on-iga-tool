"""SaaS App: mock OAuth2 client-credentials logic + bearer check (simulation, not a real OAuth2 server).

app.py declares POST /oauth/token and calls issue_token():
    request  {"client_id", "client_secret", "scope": "a b"}
    response {"access_token", "token_type": "Bearer", "expires_in", "scope"}

- Clients are registered in a JSON file:
      {"clients": {"iga-tool": {"client_secret": "...", "scopes": [...], "constraints": {...}}}}
  `scopes` is the most a client can ask for; `constraints` are app-specific
  limits carried on its tokens (e.g. which SaaS groups it may manage).
- Tokens are random strings kept in memory with their scopes and expiry, so a
  token from this app is meaningless to any other app.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import Header, HTTPException
from pydantic import BaseModel

DEFAULT_TTL_SECONDS = 300


@dataclass(frozen=True)
class Caller:
    client_id: str
    scopes: frozenset[str]
    constraints: dict = field(default_factory=dict, hash=False, compare=False)


class TokenRequest(BaseModel):
    client_id: str
    client_secret: str
    scope: str = ""


class OAuthServer:
    def __init__(self, clients_file: Path, ttl_seconds: int = DEFAULT_TTL_SECONDS):
        self.clients_file = Path(clients_file)
        self.ttl_seconds = ttl_seconds
        self._tokens: dict[str, tuple[Caller, float]] = {}
        self._lock = threading.Lock()

    def issue_token(self, req: TokenRequest) -> dict:
        """Client-credentials grant: check the client, cap the scopes, mint a short-lived token."""
        clients = json.loads(self.clients_file.read_text())["clients"]
        client = clients.get(req.client_id)
        if client is None or not secrets.compare_digest(client["client_secret"], req.client_secret):
            raise HTTPException(401, "invalid_client")
        allowed = set(client["scopes"])
        requested = set(req.scope.split()) or allowed
        if not requested <= allowed:
            raise HTTPException(400, f"invalid_scope: {sorted(requested - allowed)}")

        access_token = secrets.token_urlsafe(32)
        caller = Caller(req.client_id, frozenset(requested), client.get("constraints", {}))
        with self._lock:
            self._tokens[access_token] = (caller, time.time() + self.ttl_seconds)
        return {"access_token": access_token, "token_type": "Bearer",
                "expires_in": self.ttl_seconds, "scope": " ".join(sorted(requested))}

    def dependency(self):
        def authenticate(authorization: str | None = Header(default=None)) -> Caller:
            if not authorization or not authorization.startswith("Bearer "):
                raise HTTPException(401, "missing bearer token")
            with self._lock:
                entry = self._tokens.get(authorization.removeprefix("Bearer ").strip())
            if entry is None or entry[1] <= time.time():
                raise HTTPException(401, "invalid or expired token")
            return entry[0]

        return authenticate


def require_scopes(caller: Caller, *scopes: str) -> None:
    missing = sorted(set(scopes) - caller.scopes)
    if missing:
        raise HTTPException(403, f"token lacks required scope(s): {missing}")
