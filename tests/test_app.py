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

    def update_owned_listings(self, table, owner_uuid, changes):
        self.calls.append(("update_owned_listings", table, changes))
        written = []
        for change in changes:
            row = next(row for row in self.rows[table] if row["uuid"] == change["uuid"])
            assert row["owner_uuid"] == owner_uuid
            if change["action"] == "close":
                row["status"] = "closed"
            row.update({key: value for key, value in change.items() if key != "action"})
            written.append(row["uuid"])
        return written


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


def test_policy_acceptance_uses_authenticated_account(api, monkeypatch):
    client, database = api
    calls = []

    def accept_policy(account_uuid, policy_uuid):
        calls.append((account_uuid, policy_uuid))
        return policy_uuid == TERMS_UUID

    monkeypatch.setattr(database, "accept_policy", accept_policy, raising=False)
    url = f"/api/policies/{TERMS_UUID}/accept"
    assert client.post(url).status_code == 401
    headers = {"Authorization": "Bearer test-token"}
    assert client.post(url, headers=headers).status_code == 200
    assert client.post(f"/api/policies/{RULES_UUID}/accept", headers=headers).status_code == 403
    assert client.post("/api/policies/invalid/accept", headers=headers).status_code == 400
    assert calls == [(ACCOUNT_UUID, TERMS_UUID), (ACCOUNT_UUID, RULES_UUID)]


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


def existing_listing(owner=ACCOUNT_UUID, **fields):
    return {"uuid": str(uuid4()), "owner_uuid": owner, "title": "Before",
            "description": "Original", "status": "active",
            "expires_at": "2027-01-01T00:00:00Z", "updated_at": "2026-02-01T00:00:00Z"} | fields


@pytest.mark.parametrize("field", [
    "owner_uuid", "status", "removed_by", "removed_at", "created_by", "archived_at", "expires_at",
])
def test_listing_edit_rejects_server_fields_before_a_write(api, field):
    client, database = api
    row = existing_listing()
    database.rows["offer"] = [row]
    result = client.post("/api/sync/offer", json={"items": [{
        "uuid": row["uuid"], "action": "edit", "title": "After",
        "updated_at": "2026-02-02T00:00:00Z", field: None,
    }]}, headers={"Authorization": "Bearer test-token"})
    assert result.status_code == 400
    assert row["title"] == "Before"
    assert [table for _, table, _ in database.calls] == ["account"]


def test_owner_edit_replays_and_preserves_omitted_fields(api):
    client, database = api
    row = existing_listing()
    database.rows["offer"] = [row]
    change = {"uuid": row["uuid"], "action": "edit", "title": "After", "updated_at": "2026-02-02T00:00:00Z"}
    headers = {"Authorization": "Bearer test-token"}
    first = client.post("/api/sync/offer", json={"items": [change]}, headers=headers)
    repeat = client.post("/api/sync/offer", json={"items": [change]}, headers=headers)
    assert first.status_code == repeat.status_code == 200
    assert envelope(first)["data"]["accepted"][0]["title"] == "After"
    assert envelope(repeat)["data"]["older"][0]["description"] == "Original"
    assert len([call for call in database.calls if call[0] == "update_owned_listings"]) == 1


def test_scope_denies_foreign_missing_and_unsupported_table(api):
    client, database = api
    foreign = existing_listing(str(uuid4()))
    database.rows["offer"] = [foreign]
    headers = {"Authorization": "Bearer test-token"}
    for table, uuid in (("offer", foreign["uuid"]), ("offer", str(uuid4())), ("account", ACCOUNT_UUID)):
        response = client.post(f"/api/sync/{table}", json={"items": [{
            "uuid": uuid, "action": "close", "updated_at": "2026-02-02T00:00:00Z",
        }]}, headers=headers)
        assert response.status_code == 403
        assert envelope(response)["data"] is None
    assert not any(call[0] == "update_owned_listings" for call in database.calls)


def test_request_sync_accepts_owner_close_but_not_text_edits(api):
    client, database = api
    row = existing_listing(status="open")
    database.rows["request"] = [row]
    action = {"uuid": row["uuid"], "updated_at": "2026-02-02T00:00:00Z"}
    headers = {"Authorization": "Bearer test-token"}
    edit = client.post("/api/sync/request", json={"items": [
        {**action, "action": "edit", "title": "After"},
    ]}, headers=headers)
    close = client.post("/api/sync/request", json={"items": [
        {**action, "action": "close"},
    ]}, headers=headers)
    assert edit.status_code == 400
    assert envelope(close)["data"]["accepted"][0]["status"] == "closed"


def test_sync_reports_existing_listing_with_missing_parent(api):
    client, database = api
    category = str(uuid4())
    row = existing_listing(category_uuid=category)
    database.rows["offer"] = [row]
    response = client.post("/api/sync/offer", json={"items": [{
        "uuid": row["uuid"], "action": "close", "updated_at": "2026-02-02T00:00:00Z",
    }]}, headers={"Authorization": "Bearer test-token"})
    assert response.status_code == 200
    assert envelope(response)["feedback"]["opCode"] == "MG-601"
    assert envelope(response)["data"]["orphans"] == [{
        "uuid": row["uuid"], "missingParents": [{"table": "category", "uuid": category}],
    }]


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


def test_listing_publication_requires_current_effective_policies(api):
    client, database = api
    response = client.post("/api/requests/batch", json={"items": [{
        "uuid": str(uuid4()),
        "category_uuid": CATEGORY_UUID,
        "title": "Need a ladder",
        "description": "For one day.",
    }]}, headers={"Authorization": "Bearer test-token"})

    assert response.status_code == 201
    policy_query = next(params for method, table, params in database.calls
                        if method == "select" and table == "policy")
    assert any(key == "published_at" and value.startswith("lte.") for key, value in policy_query)
    assert any(key == "or" and "effective_at.lte." in value for key, value in policy_query)


def test_batch_requires_bearer_token(api):
    client, database = api

    result = client.post("/api/requests/batch", json={"items": []})

    assert result.status_code == 401
    assert envelope(result)["feedback"]["message"] == "A valid bearer token is required."
    assert database.calls == []


def test_conversation_actions_use_verified_actor(api, monkeypatch):
    client, database = api
    offer, thread, message = (str(uuid4()) for _ in range(3))
    open_url = f"/api/offers/{offer}/conversation"
    send_url = f"/api/conversations/{thread}/messages"
    headers = {"Authorization": "Bearer test-token"}

    def open_thread(actor, offer_uuid):
        assert (actor, offer_uuid) == (ACCOUNT_UUID, offer)
        return thread

    def send(actor, conversation_uuid, message_uuid, body):
        assert (actor, conversation_uuid, message_uuid, body) == (ACCOUNT_UUID, thread, message, "Hello")
        return message

    monkeypatch.setattr(database, "open_conversation", open_thread, raising=False)
    monkeypatch.setattr(database, "send_message", send, raising=False)
    assert client.post(open_url).status_code == 401
    assert envelope(client.post(open_url, headers=headers))["data"] == {"uuid": thread}
    assert client.post(send_url, headers=headers, json={"uuid": message, "body": " "}).status_code == 400
    assert envelope(client.post(send_url, headers=headers, json={"uuid": message, "body": " Hello "}))["data"] == {
        "uuid": message,
    }


def test_reply_uses_verified_actor_and_requires_an_offer_uuid(api, monkeypatch):
    client, database = api
    request_uuid, offer_uuid, reply_uuid = (str(uuid4()) for _ in range(3))
    url = f"/api/requests/{request_uuid}/replies"
    headers = {"Authorization": "Bearer test-token"}

    def link(actor, requested, offered):
        assert (actor, requested, offered) == (ACCOUNT_UUID, request_uuid, offer_uuid)
        return reply_uuid

    monkeypatch.setattr(database, "link_offer", link, raising=False)
    assert client.post(url, json={"offerUuid": offer_uuid}).status_code == 401
    assert client.post(url, json={"offerUuid": "invalid"}, headers=headers).status_code == 400
    assert envelope(client.post(url, json={"offerUuid": offer_uuid}, headers=headers))["data"] == {
        "uuid": reply_uuid,
    }


def test_non_ascii_bearer_token_is_rejected(api):
    client, database = api

    result = client.get("/api/requests", headers={"Authorization": "Bearer tóken"})

    assert result.status_code == 401
    assert envelope(result)["feedback"]["opCode"] == "MG-401"
    assert database.calls == []


def test_member_reviews_require_contributor_and_scope_the_query(api):
    client, database = api
    url = f"/api/members/{ACCOUNT_UUID}/reviews?pageSize=2"
    assert client.get(url).status_code == 401
    response = client.get(url, headers={"Authorization": "Bearer test-token"})
    assert response.status_code == 200
    assert envelope(response)["data"] == {"items": [], "page": 1, "pageSize": 2}
    _, table, params = database.calls[-1]
    assert table == "review"
    assert ("subject_uuid", f"eq.{ACCOUNT_UUID}") in params
    assert ("archived_at", "is.null") in params
    assert any(key == "published_at" and value.startswith("lte.") for key, value in params)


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


AUTH = {"Authorization": "Bearer test-token"}


@pytest.mark.parametrize("operation,body", [
    ("inbox", None), ("replies", None), ("evidence", None),
    ("block", {}), ("unblock", {}), ("claim", {}),
    ("report", {"type": "account", "reason": "spam", "uuid": TERMS_UUID}),
    ("suspend", {"reason": "reason"}), ("reinstate", {"reason": "reason"}),
    ("remove", {"reason": "reason"}), ("dismiss", {"reason": "reason"}),
    ("support", {}), ("role", {"role": "moderator"}), ("expiry", {"days": 30}),
    ("category", {"name": "Pilot", "active": True}),
    ("publish", {"title": "Terms", "body": "Rules", "type": "terms", "version": "1"}),
    ("deletion", {"source": "android"}), ("process", {"status": "verified", "note": "Checked"}),
    ("backup", {"status": "scheduled", "scheduledAt": "2026-01-01T00:00:00+00:00"}),
])
def test_operations_bind_actor_and_reject_denials(api, operation, body):
    client, db = api
    path = f"/api/actions/{operation}/{CATEGORY_UUID}"
    method = client.get if body is None else client.post
    assert method(path, json=body).status_code == 401
    db.operation = lambda *args: None
    assert method(path, json=body, headers=AUTH).status_code == 403
    calls = []
    db.operation = lambda *args: calls.append(args) or {"uuid": CATEGORY_UUID}
    result = method(path, json=body, headers=AUTH)
    assert result.status_code == 200
    assert result.headers["Cache-Control"] == "private, no-store"
    assert calls[0][1:] == (ACCOUNT_UUID, operation, CATEGORY_UUID, body or {})


@pytest.mark.parametrize("op", ["open", "confirm", "cancel", "read"])
def test_exchange_and_receipts_bind_participant(api, op):
    client, db = api
    paths = {"open": f"conversations/{CATEGORY_UUID}/exchanges", "read": f"messages/{CATEGORY_UUID}/read"}
    path = "/api/" + paths.get(op, f"exchanges/{CATEGORY_UUID}/{op}")
    db.act_on_exchange = lambda *args: {"uuid": args[1]} if args[:3] == (ACCOUNT_UUID, CATEGORY_UUID, op) else None
    db.mark_message_read = lambda actor, msg: "2026-01-01" if (actor, msg) == (ACCOUNT_UUID, CATEGORY_UUID) else None
    assert client.post(path).status_code == 401
    assert client.post(path, headers=AUTH, json={"uuid": RULES_UUID}).status_code == 200


def test_photo_invalid_owner_and_missing(api):
    client, db = api
    db.photo_record = lambda *args: None
    path = f"/api/offers/{CATEGORY_UUID}/photo"
    assert client.get(path).status_code == 404
    assert client.post(path, headers=AUTH, json={"jpeg": "x"}).status_code == 403
    db.photo_record = lambda *args: {"allowed": True}
    assert client.post(path, headers=AUTH, json={"jpeg": "x"}).status_code == 400
