"""Connector definitions: one version-controlled JSON file per application.

    {
      "name": "saas_app",
      "role": "source_of_truth" | "target",
      "connection": {"base_url", "client_id", "client_secret_env", "scopes": [...]},
      "schedules": [{"task": "...", "cron": "...", "apply": false}],
      "correlation_rules": [...],      # target connectors only
      "access_policies": {...}         # target connectors only
    }

`scopes` is the most the connector may ever request (its scope ceiling).
The secret itself is never in the file, only the name of the environment
variable that holds it.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from ..idp.workload import ClientCredentials, TokenSession, WorkloadAuthError
from ..validate import ValidationError, check_string

ROLES = ("source_of_truth", "target")
TASKS = ("build-warehouse", "correlate", "reconcile")


class ConnectorError(Exception):
    """Could not read from, or authenticate to, an application. Nothing was changed."""


class WriteError(Exception):
    """A write to an application did not succeed."""


class InjectedWriteFailure(WriteError):
    pass


@dataclass(frozen=True)
class Schedule:
    connector: str
    task: str
    cron: str
    apply: bool


@dataclass(frozen=True)
class ConnectorDefinition:
    name: str
    role: str
    path: Path
    sha256: str
    base_url: str
    client_id: str
    client_secret_env: str
    scopes: tuple[str, ...]
    schedules: tuple[Schedule, ...]
    raw: dict[str, Any]

    def session(self, http: httpx.Client) -> TokenSession:
        try:
            creds = ClientCredentials.from_env(self.client_id, self.client_secret_env)
        except WorkloadAuthError as e:
            raise ConnectorError(f"{self.name}: {e}") from e
        return TokenSession(self.name, self.base_url, creds, self.scopes, http)


def load_definition(path: Path, base_url_override: str | None = None) -> ConnectorDefinition:
    try:
        raw_bytes = Path(path).read_bytes()
        data = json.loads(raw_bytes)
    except (OSError, ValueError) as e:
        raise ValidationError([f"connector {path}: cannot read: {e}"]) from None
    errors: list[str] = []
    where = f"connector {Path(path).name}"
    if not isinstance(data, dict):
        raise ValidationError([f"{where}: must be a JSON object"])

    name, role = data.get("name"), data.get("role")
    check_string(name, "name", where, errors)
    if role not in ROLES:
        errors.append(f"{where}: role must be one of {list(ROLES)}")
    conn = data.get("connection")
    if not isinstance(conn, dict) or not {"base_url", "client_id", "client_secret_env", "scopes"} <= conn.keys():
        errors.append(f"{where}: connection needs base_url, client_id, client_secret_env, scopes")
        conn = {}
    elif "client_secret" in conn:
        errors.append(f"{where}: put the secret in an environment variable, not in the connector file")
    schedules: list[Schedule] = []
    for i, sch in enumerate(data.get("schedules", [])):
        if not isinstance(sch, dict) or sch.get("task") not in TASKS or not isinstance(sch.get("cron"), str):
            errors.append(f"{where}: schedules[{i}] needs task (one of {list(TASKS)}) and cron")
            continue
        schedules.append(Schedule(str(name), sch["task"], sch["cron"], bool(sch.get("apply", False))))
    if errors:
        raise ValidationError(errors)

    return ConnectorDefinition(
        name=name, role=role, path=Path(path), sha256=hashlib.sha256(raw_bytes).hexdigest(),
        base_url=base_url_override or conn["base_url"], client_id=conn["client_id"],
        client_secret_env=conn["client_secret_env"], scopes=tuple(conn["scopes"]),
        schedules=tuple(schedules), raw=data,
    )


def detail(resp: httpx.Response) -> str:
    try:
        return str(resp.json().get("detail", resp.text))
    except ValueError:
        return resp.text[:200]
