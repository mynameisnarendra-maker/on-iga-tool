"""HR App (HRMS): the source of truth for identities.

OAuth2 client credentials at POST /oauth/token; the API is read-only:
    GET /employees    scope employees:read

The HR snapshot is apps/hr_app/seed/employees.json (override with HR_DATA),
re-read on every request: editing it simulates joiners, movers and leavers
with no restart. The app never writes to it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI

from apps.hr_app.oauth import Caller, OAuthServer, TokenRequest, require_scopes


def create_app(data_file: Path, clients_file: Path, token_ttl_seconds: int = 300) -> FastAPI:
    oauth = OAuthServer(clients_file, token_ttl_seconds)
    authenticate = oauth.dependency()
    app = FastAPI(title="HR App (HRMS)")

    @app.post("/oauth/token")
    def token(req: TokenRequest) -> dict:
        """OAuth2 client-credentials token endpoint (mock)."""
        return oauth.issue_token(req)

    @app.get("/employees")
    def list_employees(caller: Caller = Depends(authenticate)) -> Any:
        require_scopes(caller, "employees:read")
        return json.loads(data_file.read_text())  # returned as stored; iga_tool validates strictly

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    return app


def app_from_env() -> FastAPI:
    return create_app(
        data_file=Path(os.environ.get("HR_DATA", Path(__file__).parent / "seed" / "employees.json")),
        clients_file=Path(os.environ.get("HR_CLIENTS", Path(__file__).with_name("clients.json"))),
    )
