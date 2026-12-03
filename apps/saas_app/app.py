"""SaaS App: user accounts and group memberships.

OAuth2 client credentials at POST /oauth/token. API and required scopes:
    GET    /users                               users:read
    POST   /users                               users:write (+ groups:write if groups given)
    PATCH  /users/{account_id}  {"enabled"}     users:write
    PUT    /users/{account_id}/groups/{group}   groups:write
    DELETE /users/{account_id}/groups/{group}   groups:write

groups:write is further limited by the client's `constraints.groups` in the
client registry: iga-tool may only manage `finance` and `retail`, so it can
never touch `admin` or any other group, whatever bug it has.

Each write is one atomic file replacement under a lock. A second account for
the same employee_id is refused with 409, so a retried create can never
produce a duplicate.
"""

from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr

from apps.saas_app.storage import read_json, write_json_atomic
from apps.saas_app.oauth import Caller, OAuthServer, TokenRequest, require_scopes

_ID_PATTERN = re.compile(r"^acc-(\d+)$")


class NewUser(BaseModel):
    model_config = ConfigDict(extra="forbid")
    employee_id: StrictStr
    groups: list[StrictStr] = []


class UserPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


def _require_group_permission(caller: Caller, groups: list[str]) -> None:
    if not groups:
        return
    require_scopes(caller, "groups:write")
    allowed = set(caller.constraints.get("groups", []))  # no constraint listed = no groups
    if denied := sorted(set(groups) - allowed):
        raise HTTPException(403, f"client {caller.client_id!r} may not manage group(s) {denied}")


def create_app(data_file: Path, clients_file: Path, token_ttl_seconds: int = 300) -> FastAPI:
    oauth = OAuthServer(clients_file, token_ttl_seconds)
    authenticate = oauth.dependency()
    lock = threading.Lock()
    app = FastAPI(title="SaaS App")

    @app.post("/oauth/token")
    def token(req: TokenRequest) -> dict:
        """OAuth2 client-credentials token endpoint (mock)."""
        return oauth.issue_token(req)

    def load() -> list[dict[str, Any]]:
        return read_json(data_file)

    def find(users: list[dict[str, Any]], account_id: str) -> dict[str, Any]:
        for user in users:
            if user.get("account_id") == account_id:
                return user
        raise HTTPException(404, f"account {account_id!r} not found")

    def next_account_id(users: list[dict[str, Any]]) -> str:
        numbers = [int(m.group(1)) for u in users if (m := _ID_PATTERN.match(str(u.get("account_id"))))]
        return f"acc-{max(numbers, default=0) + 1:04d}"

    @app.get("/users")
    def list_users(caller: Caller = Depends(authenticate)) -> Any:
        require_scopes(caller, "users:read")
        return load()

    @app.post("/users", status_code=201)
    def create_user(body: NewUser, caller: Caller = Depends(authenticate)) -> dict[str, Any]:
        groups = list(dict.fromkeys(body.groups))
        require_scopes(caller, "users:write")
        _require_group_permission(caller, groups)
        with lock:
            users = load()
            if any(u.get("employee_id") == body.employee_id for u in users):
                raise HTTPException(409, f"an account for employee {body.employee_id!r} already exists")
            user = {"account_id": next_account_id(users), "employee_id": body.employee_id,
                    "enabled": True, "groups": groups}
            users.append(user)
            write_json_atomic(data_file, users)
        return user

    @app.patch("/users/{account_id}")
    def patch_user(account_id: str, body: UserPatch, caller: Caller = Depends(authenticate)) -> dict[str, Any]:
        require_scopes(caller, "users:write")
        with lock:
            users = load()
            user = find(users, account_id)
            user["enabled"] = body.enabled
            write_json_atomic(data_file, users)
        return user

    @app.put("/users/{account_id}/groups/{group}")
    def add_group(account_id: str, group: str, caller: Caller = Depends(authenticate)) -> dict[str, Any]:
        _require_group_permission(caller, [group])
        with lock:
            users = load()
            user = find(users, account_id)
            if group not in user["groups"]:
                user["groups"].append(group)
                write_json_atomic(data_file, users)
        return user

    @app.delete("/users/{account_id}/groups/{group}")
    def remove_group(account_id: str, group: str, caller: Caller = Depends(authenticate)) -> dict[str, Any]:
        _require_group_permission(caller, [group])
        with lock:
            users = load()
            user = find(users, account_id)
            if group in user["groups"]:
                user["groups"].remove(group)
                write_json_atomic(data_file, users)
        return user

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    return app


def app_from_env() -> FastAPI:
    return create_app(
        data_file=Path(os.environ.get("SAAS_DATA", Path(__file__).parent / "seed" / "users.json")),
        clients_file=Path(os.environ.get("SAAS_CLIENTS", Path(__file__).with_name("clients.json"))),
    )
