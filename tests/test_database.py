from types import SimpleNamespace

import httpx

from moth_gold.database import SupabaseRestDatabase


def test_count_requests_exact_total_for_the_scoped_query():
    def request_count(request):
        assert request.method == "HEAD"
        assert request.headers["Prefer"] == "count=exact"
        assert request.url.params["owner_uuid"] == "eq.owner"
        assert request.url.params["updated_at"] == "gt.2026-01-01T00:00:00+00:00"
        assert "offset" not in request.url.params
        return httpx.Response(200, headers={"Content-Range": "0-0/12"})

    with httpx.Client(transport=httpx.MockTransport(request_count)) as session:
        client = SimpleNamespace(
            rest_url="https://example.test/rest/v1",
            postgrest=SimpleNamespace(headers={}, session=session),
        )
        assert SupabaseRestDatabase(client).count("offer", [
            ("select", "uuid"),
            ("owner_uuid", "eq.owner"),
            ("updated_at", "gt.2026-01-01T00:00:00+00:00"),
        ]) == 12


def test_listing_insert_returns_only_uuids():
    def insert(request):
        assert request.url.params["select"] == "uuid"
        assert request.url.params["on_conflict"] == "uuid"
        assert "ignore-duplicates" in request.headers["Prefer"]
        return httpx.Response(201, json=[{"uuid": "example"}])

    with httpx.Client(transport=httpx.MockTransport(insert)) as session:
        client = SimpleNamespace(
            rest_url="https://example.test/rest/v1",
            postgrest=SimpleNamespace(headers={}, session=session),
        )
        rows = [{"uuid": "example"}]
        assert SupabaseRestDatabase(client).insert_once("offer", rows) == rows
