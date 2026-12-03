"""Per-app client credentials, scoped tokens, and least privilege."""

from __future__ import annotations

import copy
import json

import httpx
import pytest

from conftest import HR_SECRET, SAAS_DEF, SAAS_SECRET, acct, hr
from iga_tool.idp.workload import ClientCredentials, TokenSession, WorkloadAuthError


def token(url: str, secret: str, scope: str, client_id: str = "iga-tool") -> httpx.Response:
    return httpx.post(f"{url}/oauth/token", json={"client_id": client_id, "client_secret": secret, "scope": scope})


def bearer(url: str, secret: str, scope: str) -> dict[str, str]:
    resp = token(url, secret, scope)
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture
def seeded(env):
    env.write([hr("E1")], [acct("acc-1", "E1", groups=["retail", "admin"])])
    return env


def test_token_endpoint_rejects_bad_client(stack):
    assert token(stack.hr_url, "wrong", "employees:read").status_code == 401
    assert token(stack.hr_url, HR_SECRET, "employees:read", client_id="someone").status_code == 401
    assert token(stack.saas_url, HR_SECRET, "users:read").status_code == 401  # HR secret is not valid at SaaS


@pytest.mark.parametrize("url,secret,scope", [
    ("hr", HR_SECRET, "employees:write"),       # HR access is read-only
    ("saas", SAAS_SECRET, "admin:write"),
    ("saas", SAAS_SECRET, "users:read groups:delete"),
])
def test_token_endpoint_refuses_scopes_beyond_client_grant(stack, url, secret, scope):
    base = stack.hr_url if url == "hr" else stack.saas_url
    assert token(base, secret, scope).status_code == 400


def test_tokens_are_short_lived_and_carry_requested_scopes_only(stack):
    body = token(stack.saas_url, SAAS_SECRET, "users:read").json()
    assert body["scope"] == "users:read" and body["expires_in"] <= 300


def test_apps_reject_missing_or_foreign_tokens(stack, seeded):
    assert httpx.get(f"{stack.saas_url}/users").status_code == 401
    assert httpx.get(f"{stack.hr_url}/employees").status_code == 401
    hr_token = bearer(stack.hr_url, HR_SECRET, "employees:read")
    assert httpx.get(f"{stack.saas_url}/users", headers=hr_token).status_code == 401


def test_read_scope_cannot_write(stack, seeded):
    h = bearer(stack.saas_url, SAAS_SECRET, "users:read")
    assert httpx.patch(f"{stack.saas_url}/users/acc-1", json={"enabled": False}, headers=h).status_code == 403
    assert httpx.post(f"{stack.saas_url}/users", json={"employee_id": "E9"}, headers=h).status_code == 403


def test_groups_write_is_limited_to_managed_groups(stack, seeded):
    h = bearer(stack.saas_url, SAAS_SECRET, "groups:write")
    assert httpx.delete(f"{stack.saas_url}/users/acc-1/groups/admin", headers=h).status_code == 403
    assert httpx.put(f"{stack.saas_url}/users/acc-1/groups/superuser", headers=h).status_code == 403
    assert httpx.delete(f"{stack.saas_url}/users/acc-1/groups/retail", headers=h).status_code == 200
    assert seeded.by_employee()["E1"]["groups"] == ["admin"]


def test_saas_refuses_second_account_for_same_employee(stack, seeded):
    h = bearer(stack.saas_url, SAAS_SECRET, "users:write groups:write")
    resp = httpx.post(f"{stack.saas_url}/users", json={"employee_id": "E1", "groups": ["retail"]}, headers=h)
    assert resp.status_code == 409
    assert len(seeded.users()) == 1


def test_workload_never_requests_beyond_connector_scope_ceiling(stack):
    with httpx.Client() as http:
        session = TokenSession("saas_app", stack.saas_url, ClientCredentials("iga-tool", SAAS_SECRET),
                               ["users:read"], http)
        assert session.token(["users:read"])
        with pytest.raises(WorkloadAuthError):
            session.token(["users:write"])


def test_missing_client_secret_exits_3_with_no_writes(env, monkeypatch):
    monkeypatch.delenv("IGA_SAAS_CLIENT_SECRET")
    env.write([hr("E1")], [])
    before = env.saas_sha()
    assert env.apply() == 3
    assert env.saas_sha() == before


def test_wrong_client_secret_exits_3(env, monkeypatch):
    monkeypatch.setenv("IGA_HR_CLIENT_SECRET", "wrong")
    env.write([hr("E1")], [])
    assert env.apply() == 3


def test_secret_in_connector_file_is_rejected(env):
    d = copy.deepcopy(SAAS_DEF)
    d["connection"]["client_secret"] = "plaintext"
    env.set_saas_definition(d)
    env.write([hr("E1")], [])
    assert env.apply() == 2


def test_no_secrets_or_tokens_in_tool_data(env):
    env.write([hr("E1")], [])
    assert env.apply() == 0
    for path in env.settings.data_dir.iterdir():
        text = path.read_text()
        assert HR_SECRET not in text and SAAS_SECRET not in text
        assert "access_token" not in text
    assert json.loads(env.settings.warehouse.read_text())["identities"]["E1"]
