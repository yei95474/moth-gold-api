"""Opt-in protected preview smoke tests. No secrets or production URLs in source."""
import os
from urllib.parse import urlparse
from uuid import uuid4
from datetime import datetime, timezone

import httpx
import pytest

from moth_gold.table_registry import TABLES

pytestmark = pytest.mark.skipif(not os.getenv("LE2_TEST_URL"), reason="Requires isolated preview sessions")


@pytest.fixture(scope="module")
def preview():
    url = os.environ["LE2_TEST_URL"]
    parsed = urlparse(url)
    if (parsed.scheme != "https" or not parsed.hostname.startswith("moth-gold-le2-hosted-test-")
            or not parsed.hostname.endswith("-yei95474s-projects.vercel.app")):
        pytest.fail("Only isolated LE2 deployments may run this suite")
    base = "https://" + parsed.hostname
    with httpx.Client(timeout=20) as client:
        assert client.get(base + "/api/health").status_code in (401, 403, 302, 307)
        assert client.get(url, follow_redirects=True).status_code == 200
        assert client.get(base + "/__le2_backend/api/health").status_code == 403

        def request(role, path, body=None, expected=200):
            headers = {"Authorization": "Bearer " + os.environ["LE2_TEST_" + role]}
            result = client.request("GET" if body is None else "POST", base + "/api/" + path,
                                    headers=headers, json=body)
            assert result.status_code == expected
            return result.json()["data"]

        yield request


def test_preview_full_is_scoped_and_paged(preview):
    preview("MEMBER", "sync/full", expected=403)
    data = preview("SYSTEM", "sync/full?pageSize=1")
    assert set(data) == set(TABLES)
    assert all(len(page["items"]) <= 1 for page in data.values())
    assert all("body" not in item for item in data["message"]["items"])
    assert all("provider_subject" not in item and "email" not in item for item in data["credential"]["items"])


def test_preview_mixed_missing_parents_and_limits(preview):
    def orphan():
        return {"uuid": str(uuid4()), "target": str(uuid4()), "action": "send",
                "updated_at": datetime.now(timezone.utc).isoformat(), "data": {"body": "Orphan test"}}

    batch = [orphan() for _ in range(100)]
    result = preview("MEMBER", "sync/message", {"items": batch})
    assert len(result["orphans"]) == 100 and not result["accepted"]
    preview("MEMBER", "sync/message", {"items": batch + [orphan()]}, expected=400)


def test_preview_member_cannot_read_staff_queues(preview):
    for table in ["staff_role_assignment", "setting", "moderation_action", "backup_run", "credential"]:
        preview("MEMBER", "sync/" + table, expected=403)


def test_preview_since_and_archived_message_redaction(preview):
    assert preview("MEMBER", "sync/message?since=2099-01-01T00:00:00Z")["total"] == 0
    page = preview("MEMBER", "sync/message")
    assert all(not row.get("body") for row in page["items"] if row.get("archived_at"))
