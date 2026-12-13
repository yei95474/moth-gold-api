import base64
import json

import httpx
import pytest

from app import create_app
from moth_gold import google_auth

AUTH_ID = "fb49fb6e-e479-43c6-9850-a5ec8233ea00"
ACCOUNT_ID = "89287e90-f39f-42e1-920b-b6b4a411d9de"
ORIGIN = "https://fixture.supabase.co"


def access_token(**claims):
    payload = {"iss": ORIGIN + "/auth/v1", "role": "authenticated", "sub": AUTH_ID,
               "amr": [{"method": "oauth"}], **claims}
    middle = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return "header." + middle + ".signature"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", ORIGIN)
    monkeypatch.setenv("SUPABASE_AUTH_PUBLISHABLE_KEY", "sb_publishable_fixture")
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setenv("CODE_NAME_WEB_PROXY_KEY", "fixture-proxy")
    monkeypatch.setenv("SESSION_TOKENS", json.dumps({"temporary": ACCOUNT_ID}))

    class FixtureDatabase:
        linked = ACCOUNT_ID
        role = "contributor"
        status = "active"
        eligibility = "verified"

        def resolve_google_account(self, subject):
            assert subject == "1234567890123"
            return self.linked

        def select(self, table, params):
            if table == "account":
                assert ("uuid", "eq." + ACCOUNT_ID) in params
                return [{"uuid": ACCOUNT_ID, "account_status": self.status,
                         "account_role": self.role, "eligibility": self.eligibility}]
            assert table in {"offer", "request"}
            assert ("owner_uuid", "eq." + ACCOUNT_ID) in params
            return []

        def count(self, table, params):
            assert ("owner_uuid", "eq." + ACCOUNT_ID) in params
            return 0

    database = FixtureDatabase()
    app = create_app(database_factory=lambda: database)
    return app.test_client(), database


def server_user(monkeypatch, status=200, identity_provider="google", user_id=AUTH_ID):
    calls = []

    def auth_response(request):
        calls.append(request)
        assert str(request.url) == ORIGIN + "/auth/v1/user"
        assert request.headers["apikey"] == "sb_publishable_fixture"
        return httpx.Response(status, json={
            "id": user_id, "user_metadata": {"sub": "do-not-trust-this"},
            "identities": [{"provider": identity_provider, "identity_data": {"sub": "1234567890123"}}],
        })

    monkeypatch.setattr(google_auth, "_auth_client", httpx.Client(transport=httpx.MockTransport(auth_response)))
    return calls


def request_session(client, token, path="/api/auth/contributor"):
    return client.get(path, headers={"X-Code-Name-Web-Proxy-Key": "fixture-proxy",
                                     "Authorization": "Bearer " + token})


def test_verified_google_session_uses_marketplace_link_and_scoped_sync(client, monkeypatch):
    web, _ = client
    requests = server_user(monkeypatch)
    result = request_session(web, access_token())
    assert result.status_code == 200
    assert result.json["data"] == {"status": "ready"}
    assert "no-store" in result.headers["Cache-Control"]
    for table in ("offer", "request"):
        result = request_session(web, access_token(), f"/api/sync/{table}")
        assert result.json["data"]["total"] == 0
    assert len(requests) == 3


@pytest.mark.parametrize("changes", [
    {"linked": None}, {"status": "suspended"}, {"eligibility": "pending"}, {"role": "administrator"},
])
def test_identity_does_not_grant_marketplace_access(client, monkeypatch, changes):
    web, database = client
    for name, value in changes.items():
        setattr(database, name, value)
    server_user(monkeypatch)
    assert request_session(web, access_token()).status_code == 403


@pytest.mark.parametrize("status,provider,method", [
    (401, "google", "oauth"), (200, "github", "oauth"), (200, "google", "password"),
])
def test_wrong_or_unverified_credentials_are_denied(client, monkeypatch, status, provider, method):
    web, _ = client
    server_user(monkeypatch, status=status, identity_provider=provider)
    assert request_session(web, access_token(amr=[{"method": method}])).status_code == 401


def test_rejects_foreign_issuers_and_production_fixture_tokens(client, monkeypatch):
    web, _ = client
    calls = server_user(monkeypatch)
    assert request_session(web, access_token(iss="https://foreign.example/auth/v1")).status_code == 401
    assert request_session(web, "temporary").status_code == 401
    assert not calls
