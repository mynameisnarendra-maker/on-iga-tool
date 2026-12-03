"""Test harness: runs the real HR App and SaaS App on free local ports.

Apps start once per session with test client registries. Every test gets
fresh HR/SaaS data, a fresh iga_tool data dir, and its own copy of the
connector definitions.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import socket
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from apps.hr_app.app import create_app as create_hr_app
from apps.saas_app.app import create_app as create_saas_app
from iga_tool.audit import read_events
from iga_tool.cli import main
from iga_tool.tasks import Settings

REPO = Path(__file__).resolve().parent.parent.parent
HR_SECRET, SAAS_SECRET = "test-hr-secret", "test-saas-secret"
MANAGED = {"finance", "retail"}
HR_DEF: dict[str, Any] = json.loads((REPO / "iga_tool/connectors/hr_app.json").read_text())
SAAS_DEF: dict[str, Any] = json.loads((REPO / "iga_tool/connectors/saas_app.json").read_text())
POLICY: dict[str, Any] = SAAS_DEF["access_policies"]


def hr(eid: str, status: str = "active", dept: str = "Retail") -> dict[str, Any]:
    return {"employee_id": eid, "status": status, "department": dept}


def acct(account_id: str, employee_id: str | None, enabled: bool = True, groups: list[str] | None = None) -> dict[str, Any]:
    return {"account_id": account_id, "employee_id": employee_id, "enabled": enabled, "groups": list(groups or [])}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Server:
    def __init__(self, app: Any, port: int):
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self) -> None:
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("server did not start")
            time.sleep(0.02)

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)


@dataclass
class Stack:
    hr_url: str
    saas_url: str
    hr_file: Path
    saas_file: Path


@pytest.fixture(scope="session")
def stack(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("apps")
    hr_file, saas_file = root / "employees.json", root / "users.json"
    hr_file.write_text("[]")
    saas_file.write_text("[]")
    registries = {}
    for app, secret in (("hr_app", HR_SECRET), ("saas_app", SAAS_SECRET)):
        reg = json.loads((REPO / f"apps/{app}/clients.json").read_text())
        reg["clients"]["iga-tool"]["client_secret"] = secret
        registries[app] = root / f"{app}_clients.json"
        registries[app].write_text(json.dumps(reg))

    os.environ["IGA_HR_CLIENT_SECRET"] = HR_SECRET
    os.environ["IGA_SAAS_CLIENT_SECRET"] = SAAS_SECRET
    hr_port, saas_port = _free_port(), _free_port()
    servers = [_Server(create_hr_app(hr_file, registries["hr_app"]), hr_port),
               _Server(create_saas_app(saas_file, registries["saas_app"]), saas_port)]
    for s in servers:
        s.start()
    yield Stack(f"http://127.0.0.1:{hr_port}", f"http://127.0.0.1:{saas_port}", hr_file, saas_file)
    for s in servers:
        s.stop()


def write_connectors(directory: Path, stack: Stack, saas_def: dict[str, Any]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    hr_def = copy.deepcopy(HR_DEF)
    hr_def["connection"]["base_url"] = stack.hr_url
    saas_def = copy.deepcopy(saas_def)
    saas_def["connection"]["base_url"] = stack.saas_url
    (directory / "hr_app.json").write_text(json.dumps(hr_def, indent=2))
    (directory / "saas_app.json").write_text(json.dumps(saas_def, indent=2))
    return directory


class Env:
    def __init__(self, stack: Stack, tmp: Path):
        self.stack = stack
        self.tmp = tmp
        self.settings = Settings(data_dir=tmp / "iga", connectors_dir=write_connectors(tmp / "connectors", stack, SAAS_DEF))

    def write(self, employees: Any, users: Any) -> None:
        for path, data in ((self.stack.hr_file, employees), (self.stack.saas_file, users)):
            path.write_text(data if isinstance(data, str) else json.dumps(data, indent=2))

    def set_saas_definition(self, saas_def: dict[str, Any]) -> None:
        d = write_connectors(self.tmp / f"connectors-{time.monotonic_ns()}", self.stack, saas_def)
        self.settings = replace(self.settings, connectors_dir=d)

    def cli(self, *argv: str, settings: Settings | None = None) -> int:
        return main(list(argv), settings or self.settings)

    def build(self) -> int:
        return self.cli("task", "build-warehouse")

    def correlate(self) -> int:
        return self.cli("task", "correlate")

    def plan(self) -> int:
        return self.cli("task", "reconcile")

    def apply(self, *extra: str) -> int:
        return self.cli("task", "reconcile", "--apply", *extra)

    def users(self) -> list[dict[str, Any]]:
        return json.loads(self.stack.saas_file.read_text())

    def by_employee(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for u in self.users():
            if u["employee_id"] is not None:
                assert u["employee_id"] not in out, f"duplicate account for {u['employee_id']}"
                out[u["employee_id"]] = u
        return out

    def saas_sha(self) -> str:
        return hashlib.sha256(self.stack.saas_file.read_bytes()).hexdigest()

    def audit(self) -> list[dict[str, Any]]:
        return read_events(self.settings.audit_log)

    def warehouse(self) -> dict[str, Any] | None:
        p = self.settings.warehouse
        return json.loads(p.read_text()) if p.exists() else None


@pytest.fixture
def env(stack: Stack, tmp_path: Path) -> Env:
    return Env(stack, tmp_path)
