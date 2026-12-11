import json
from uuid import uuid4

import pytest

from app import create_app


ACCOUNT_UUID = "ac6e8ca4-591b-4aa3-8db7-98e69fd73017"
CATEGORY_UUID = "b2267780-d0e9-4bf8-a38a-2cb86f516fa8"
PILOT_AREA_UUID = "5ca1b932-8f33-40a9-b21a-011440544321"
TERMS_UUID = "65e6266e-60ef-4ba9-9b6b-b56e49e3f7d8"
RULES_UUID = "0c761181-84e2-4425-95bb-8c8d14bb4aac"


class FakeDatabase:
    def __init__(self):
        self.calls = []
        self.rows = {"offer": [], "request": []}
        self.tables = {
            "account": [
                {
                    "uuid": ACCOUNT_UUID,
                    "account_role": "contributor",
                    "account_status": "active",
                    "eligibility": "verified",
                    "pilot_area_uuid": PILOT_AREA_UUID,
                    "display_name": "Moth Member",
                }
            ],
            "category": [{"uuid": CATEGORY_UUID}],
            "setting": [{"value": "30"}],
            "policy": [
                {
                    "uuid": TERMS_UUID,
                    "policy_type": "terms",
                    "published_at": "2026-01-01T00:00:00Z",
                },
                {
                    "uuid": RULES_UUID,
                    "policy_type": "community_rules",
                    "published_at": "2026-01-01T00:00:00Z",
                },
            ],
            "policy_acceptance": [
                {"policy_uuid": TERMS_UUID},
                {"policy_uuid": RULES_UUID},
            ],
            "pilot_area": [{"uuid": PILOT_AREA_UUID, "name": "Pilot", "is_active": True}],
        }

    def select(self, table, params):
        self.calls.append(("select", table, params))
        return list(self.tables.get(table, self.rows.get(table, [])))

    def count(self, table, params):
        self.calls.append(("count", table, params))
        return len(self.tables.get(table, self.rows.get(table, [])))

    def insert_once(self, table, rows):
        self.calls.append(("insert_once", table, rows))
        known = {row["uuid"] for row in self.rows[table]}
        inserted = [row for row in rows if row["uuid"] not in known]
        self.rows[table].extend(inserted)
        return inserted

    def upsert_rows(self, table, rows):
        for row in rows:
            existing = next((item for item in self.rows[table] if item["uuid"] == row["uuid"]), None)
            if existing:
                existing.update(row)
            else:
                self.rows[table].append(dict(row))
        return rows


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv(
        "SESSION_TOKENS",
        json.dumps({"test-token": ACCOUNT_UUID}),
    )
    database = FakeDatabase()
    application = create_app(database_factory=lambda: database)
    application.config.update(TESTING=True)
    return application.test_client(), database


def envelope(response):
    body = response.get_json()
    assert set(body) == {"data", "feedback"}
    assert set(body["feedback"]) == {"opCode", "message"}
    return body


def test_health_runs_light_query_and_returns_standard_envelope(api):
    client, database = api

    result = client.get("/api/health")

    assert result.status_code == 200
    assert envelope(result)["data"] == {"status": "ok"}
    assert database.calls == [
        ("select", "setting", [("select", "uuid"), ("limit", "1")])
    ]


def test_public_policy_uses_effective_published_records(api):
    client, database = api
    database.tables["policy"] = [{"uuid": TERMS_UUID, "policy_type": "terms", "body": "Public terms"}]
    result = client.get("/api/policies/terms")
    assert result.status_code == 200
    assert envelope(result)["data"]["body"] == "Public terms"
    method, table, query = database.calls[0]
    assert (method, table) == ("select", "policy")
    assert ("policy_type", "eq.terms") in query
    assert ("archived_at", "is.null") in query
    assert any(key == "published_at" and value.startswith("lte.") for key, value in query)
    assert any(key == "or" and "effective_at.lte." in value for key, value in query)


def test_public_policy_does_not_query_an_unknown_type(api):
    client, database = api
    assert client.get("/api/policies/draft").status_code == 404
    assert database.calls == []


def test_sync_pull_is_authenticated_and_paged(api):
    client, database = api
    database.rows["offer"] = [
        {"uuid": str(uuid4()), "owner_uuid": ACCOUNT_UUID, "status": "active",
         "updated_at": "2026-01-01T00:00:00+00:00"}
    ]
    result = client.get("/api/sync/offer?page=1&pageSize=1", headers={"Authorization": "Bearer test-token"})
    assert result.status_code == 200
    assert envelope(result)["data"]["pageSize"] == 1
    assert envelope(result)["data"]["total"] == 1
    scope = ("owner_uuid", "eq." + ACCOUNT_UUID)
    assert all(scope in params for _, table, params in database.calls if table == "offer")


def test_sync_pull_requires_bearer_and_scope(api):
    client, database = api
    assert client.get("/api/sync/offer").status_code == 401
    assert database.calls == []
    headers = {"Authorization": "Bearer test-token"}
    assert client.get("/api/sync/message", headers=headers).status_code == 403
    assert client.get("/api/sync/offer?since=2026-01-01", headers=headers).status_code == 400
    assert all(table == "account" for _, table, _ in database.calls)


def test_sync_push_does_not_disclose_or_overwrite_another_owners_row(api):
    client, database = api
    stored = {"uuid": str(uuid4()), "owner_uuid": str(uuid4()), "title": "Private",
              "updated_at": "2026-02-01T00:00:00+00:00"}
    database.rows["offer"] = [stored]
    result = client.post("/api/sync/offer", json={"items": [{
        "uuid": stored["uuid"], "updated_at": "2026-01-01T00:00:00+00:00",
    }]}, headers={"Authorization": "Bearer test-token"})
    assert result.status_code == 403
    assert envelope(result)["data"] is None
    assert database.rows["offer"] == [stored]


def test_sync_push_rejects_unknown_columns_and_reports_orphans(api):
    client, database = api
    database.rows["photo"] = []
    row_uuid = str(uuid4())
    result = client.post(
        "/api/sync/photo",
        json={"items": [{"uuid": row_uuid, "offer_uuid": str(uuid4()), "storage_path": "x", "unknown": True}]},
        headers={"Authorization": "Bearer test-token"},
    )
    assert result.status_code == 400
    result = client.post(
        "/api/sync/photo",
        json={"items": [{"uuid": row_uuid, "offer_uuid": str(uuid4()), "storage_path": "x"}]},
        headers={"Authorization": "Bearer test-token"},
    )
    assert result.status_code == 200
    assert envelope(result)["data"]["orphans"]
    assert database.rows["photo"] == []


def test_sync_push_is_idempotent_and_older_write_returns_stored_row(api):
    client, database = api
    row_uuid = str(uuid4())
    headers = {"Authorization": "Bearer test-token"}
    current = {"uuid": row_uuid, "owner_uuid": ACCOUNT_UUID, "category_uuid": CATEGORY_UUID,
               "pilot_area_uuid": PILOT_AREA_UUID, "kind": "good,",
               "title": "Current", "description": "Current", "status": "active",
               "expires_at": "2027-01-01T00:00:00+00:00", "updated_at": "2026-02-01T00:00:00+00:00"}
    first = client.post("/api/sync/offer", json={"items": [current]}, headers=headers)
    assert first.status_code == 200
    older = {**current, "title": "Older", "updated_at": "2026-01-01T00:00:00+00:00"}
    second = client.post("/api/sync/offer", json={"items": [older]}, headers=headers)
    assert second.status_code == 200
    assert envelope(second)["data"]["older"][0]["title"] == "Current"
    assert len(database.rows["offer"]) == 1


def test_web_proxy_key_is_open_locally_when_unset(api, monkeypatch):
    monkeypatch.delenv("CODE_NAME_WEB_PROXY_KEY", raising=False)
    monkeypatch.delenv("VERCEL_ENV", raising=False)
    client, _ = api
    assert client.get("/api/health").status_code == 200


def test_web_proxy_rejects_missing_and_wrong_key_on_vercel(api, monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setenv("CODE_NAME_WEB_PROXY_KEY", "right")
    client, _ = api
    monkeypatch.setenv("CODE_NAME_API_PROXY_KEY", "api-right")
    for headers in ({}, {"X-Code-Name-Web-Proxy-Key": "wrong"}):
        result = client.get("/api/health", headers=headers)
        assert result.status_code == 403
        assert "X-Code-Name-Api-Proxy-Key" not in result.headers


def test_web_proxy_accepts_right_key_and_adds_api_key(api, monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setenv("MOTH_GOLD_WEB_PROXY_KEY", "right")
    monkeypatch.setenv("MOTH_GOLD_API_PROXY_KEY", "api-right")
    client, _ = api
    result = client.get("/api/health", headers={"X-Code-Name-Web-Proxy-Key": "right"})
    assert result.status_code == 200
    assert result.headers["X-Code-Name-Api-Proxy-Key"] == "api-right"


def test_health_returns_503_when_supabase_env_missing(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    application = create_app()
    application.config.update(TESTING=True)

    result = application.test_client().get("/api/health")

    assert result.status_code == 503
    assert envelope(result)["feedback"]["opCode"] == "MG-504"


def test_health_returns_503_when_publishable_key_refused(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_KEY", "sb_publishable_example")
    application = create_app()
    application.config.update(TESTING=True)

    result = application.test_client().get("/api/health")

    assert result.status_code == 503
    assert envelope(result)["feedback"]["opCode"] == "MG-504"


def test_cors_preflight_uses_standard_envelope(api):
    client, database = api

    result = client.options(
        "/api/offers",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert result.status_code == 200
    assert envelope(result)["feedback"]["message"] == "CORS preflight."
    assert result.headers["Access-Control-Allow-Origin"] == "http://localhost:3000"
    assert database.calls == []


def test_public_offer_list_is_paged_and_hides_suspended_owners(api):
    client, database = api
    database.rows["offer"] = [
        {
            "uuid": str(uuid4()),
            "owner_uuid": ACCOUNT_UUID,
            "pilot_area_uuid": PILOT_AREA_UUID,
            "title": "Active offer",
        },
        {
            "uuid": str(uuid4()),
            "owner_uuid": "d6afef98-6aca-4b54-8229-6218313b90b2",
            "pilot_area_uuid": PILOT_AREA_UUID,
            "title": "Unavailable offer",
        },
    ]
    database.tables["account"].append(
        {
            "uuid": "d6afef98-6aca-4b54-8229-6218313b90b2",
            "display_name": "Suspended",
            "account_status": "suspended",
        }
    )

    result = client.get("/api/offers?page=2&pageSize=10&q=offer")

    assert result.status_code == 200
    data = envelope(result)["data"]
    assert data["page"] == 2
    assert data["pageSize"] == 10
    assert [item["title"] for item in data["items"]] == ["Active offer"]
    assert data["items"][0]["owner"]["displayName"] == "Moth Member"
    offer_query = next(call[2] for call in database.calls if call[1] == "offer")
    assert ("limit", "10") in offer_query
    assert ("offset", "10") in offer_query


def test_offer_batch_retry_inserts_each_uuid_once(api):
    client, database = api
    body = {
        "items": [
            {
                "uuid": str(uuid4()),
                "category_uuid": CATEGORY_UUID,
                "kind": "good",
                "title": "Garden tools",
                "description": "A useful set of garden tools.",
                "price_amount": "12.50",
            }
        ]
    }
    headers = {"Authorization": "Bearer test-token"}

    first = client.post("/api/offers/batch", json=body, headers=headers)
    second = client.post("/api/offers/batch", json=body, headers=headers)

    assert first.status_code == 201
    assert envelope(first)["data"] == {"created": 1}
    assert second.status_code == 200
    assert envelope(second)["data"] == {"created": 0}
    assert len(database.rows["offer"]) == 1
    inserted = database.rows["offer"][0]
    assert inserted["owner_uuid"] == ACCOUNT_UUID
    assert inserted["created_by"] == ACCOUNT_UUID
    assert inserted["expires_at"]
    assert len([call for call in database.calls if call[:2] == ("insert_once", "offer")]) == 2


def test_request_batch_retry_inserts_each_uuid_once(api):
    client, database = api
    body = {
        "items": [
            {
                "uuid": str(uuid4()),
                "category_uuid": CATEGORY_UUID,
                "title": "Need a ladder",
                "description": "Borrowing a ladder for one day.",
            }
        ]
    }
    headers = {"Authorization": "Bearer test-token"}

    first = client.post("/api/requests/batch", json=body, headers=headers)
    second = client.post("/api/requests/batch", json=body, headers=headers)

    assert first.status_code == 201
    assert envelope(first)["data"] == {"created": 1}
    assert second.status_code == 200
    assert envelope(second)["data"] == {"created": 0}
    assert len(database.rows["request"]) == 1
    assert database.rows["request"][0]["owner_uuid"] == ACCOUNT_UUID


def test_batch_requires_bearer_token(api):
    client, database = api

    result = client.post("/api/requests/batch", json={"items": []})

    assert result.status_code == 401
    assert envelope(result)["feedback"]["message"] == "A valid bearer token is required."
    assert database.calls == []


def test_non_ascii_bearer_token_is_rejected(api):
    client, database = api

    result = client.get("/api/requests", headers={"Authorization": "Bearer tóken"})

    assert result.status_code == 401
    assert envelope(result)["feedback"]["opCode"] == "MG-401"
    assert database.calls == []


def test_list_page_size_is_bounded(api):
    client, database = api

    result = client.get("/api/offers?pageSize=51")

    assert result.status_code == 400
    assert envelope(result)["data"] is None
    assert database.calls == []


def test_database_exception_is_sanitized_for_client(monkeypatch):
    class BrokenDatabase:
        def select(self, table, params):
            raise RuntimeError("private database detail")

    monkeypatch.setenv(
        "SESSION_TOKENS",
        json.dumps({"test-token": ACCOUNT_UUID}),
    )
    app = create_app(database_factory=BrokenDatabase)
    app.config.update(TESTING=True)
    result = app.test_client().get("/api/requests", headers={"Authorization": "Bearer test-token"})

    assert result.status_code == 500
    body = envelope(result)
    assert "private database detail" not in body["feedback"]["message"]
    assert body["feedback"]["opCode"] == "MG-500"
