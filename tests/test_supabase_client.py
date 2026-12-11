import base64
import json
from types import SimpleNamespace

import httpx
import pytest

from moth_gold import supabase_client
from moth_gold.database import SupabaseRestDatabase
from moth_gold.errors import DatabaseConfigurationError, DatabaseRequestError


def _make_jwt(role, **extra):
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode("ascii").rstrip("=")
    payload = base64.urlsafe_b64encode(
        json.dumps({"role": role, **extra}).encode("utf-8")
    ).decode("ascii").rstrip("=")
    return f"{header}.{payload}.signature"


@pytest.fixture(autouse=True)
def clear_supabase_cache(monkeypatch):
    supabase_client._CLIENT_CACHE.clear()
    monkeypatch.setattr(supabase_client, "_DOTENV_LOADED", True)
    yield
    supabase_client._CLIENT_CACHE.clear()


def test_get_supabase_raises_plain_error_when_env_missing(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    with pytest.raises(DatabaseConfigurationError, match="SUPABASE_URL and SUPABASE_KEY"):
        supabase_client.get_supabase()

    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    with pytest.raises(DatabaseConfigurationError, match="SUPABASE_KEY"):
        supabase_client.get_supabase()

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.setenv("SUPABASE_KEY", "sb_secret_test")
    with pytest.raises(DatabaseConfigurationError, match="SUPABASE_URL"):
        supabase_client.get_supabase()


def test_get_supabase_refuses_publishable_and_non_service_role_keys(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")

    for bad_key in ("sb_publishable_123", _make_jwt("anon"), "not-a-valid-key"):
        monkeypatch.setenv("SUPABASE_KEY", bad_key)
        with pytest.raises(DatabaseConfigurationError, match="service_role"):
            supabase_client.get_supabase(require_server_key=True)


def test_get_supabase_caches_client_per_url_and_key_over_http1(monkeypatch):
    created = []
    real_create_client = supabase_client.create_client

    def spy_create_client(url, key, options=None):
        client = real_create_client(url, key, options=options)
        created.append(client)
        return client

    monkeypatch.setattr(supabase_client, "create_client", spy_create_client)
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_KEY", _make_jwt("service_role"))

    first = supabase_client.get_supabase(require_server_key=True)
    second = supabase_client.get_supabase(require_server_key=True)
    assert first is second
    assert len(created) == 1
    assert created[0].postgrest.session._transport._pool._http2 is False

    monkeypatch.setenv("SUPABASE_KEY", _make_jwt("service_role", iss="second"))
    third = supabase_client.get_supabase(require_server_key=True)
    assert third is not first
    assert len(created) == 2


def test_database_retries_dropped_read_once_and_never_retries_write():
    attempts = {"GET": 0, "POST": 0}

    class FakeResponse:
        def __init__(self, data):
            self._data = data
            self.content = b"[]"

        def raise_for_status(self):
            return None

        def json(self):
            return self._data

    class FakeSession:
        def request(self, method, url, params=None, json=None, headers=None):
            attempts[method] += 1
            if method == "GET" and attempts["GET"] == 1:
                raise httpx.RemoteProtocolError("connection dropped")
            if method == "POST":
                raise httpx.RemoteProtocolError("connection dropped")
            return FakeResponse([{"uuid": "11111111-1111-1111-1111-111111111111"}])

    fake_client = SimpleNamespace(
        rest_url="https://example.supabase.co/rest/v1",
        postgrest=SimpleNamespace(headers={"apikey": "k"}, session=FakeSession()),
    )
    db = SupabaseRestDatabase(fake_client)

    rows = db.select("setting", [("select", "uuid"), ("limit", "1")])
    assert len(rows) == 1
    assert attempts["GET"] == 2

    with pytest.raises(DatabaseRequestError):
        db.insert_once("offer", [{"uuid": "11111111-1111-1111-1111-111111111111"}])
    assert attempts["POST"] == 1



def test_secret_key_uses_the_rest_gateway_without_a_bearer_header(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_KEY", "sb_secret_test")
    client = supabase_client.get_supabase(require_server_key=True)

    assert client is supabase_client.get_supabase(require_server_key=True)
    assert client.rest_url == "https://example.supabase.co/rest/v1"
    assert client.postgrest.headers == {"apikey": "sb_secret_test"}
