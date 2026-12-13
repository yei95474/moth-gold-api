import re

import httpx

from .errors import DatabaseRequestError
from .supabase_client import execute_read, execute_write, get_supabase


class SupabaseRestDatabase:
    def __init__(self, client=None):
        self._client = client

    def _get_client(self):
        if self._client is not None:
            return self._client
        return get_supabase(require_server_key=True)

    def _request(self, method, table, params=None, rows=None, prefer=None, count=False):
        client = self._get_client()
        postgrest = client.postgrest
        headers = dict(postgrest.headers)
        headers["Accept"] = "application/json"
        if rows is not None:
            headers["Content-Type"] = "application/json"
        if prefer:
            headers["Prefer"] = prefer

        url = f"{client.rest_url}/{table}"

        def _send():
            result = postgrest.session.request(
                method,
                url,
                params=params,
                json=rows,
                headers=headers,
            )
            result.raise_for_status()
            if count:
                return int(result.headers.get("Content-Range", "").rsplit("/", 1)[-1])
            return result.json() if result.content else []

        try:
            if method in {"GET", "HEAD"}:
                return execute_read(_send)
            return execute_write(_send)
        except httpx.HTTPStatusError as error:
            response = error.response
            try:
                payload = response.json()
            except ValueError:
                payload = None
            code = payload.get("code") if isinstance(payload, dict) else None
            safe_code = code if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", code) else "unknown"
            raise DatabaseRequestError(f"Supabase REST returned HTTP {response.status_code} ({safe_code})") from error
        except httpx.HTTPError as error:
            raise DatabaseRequestError("Supabase REST request failed") from error
        except ValueError as error:
            raise DatabaseRequestError("Supabase REST returned invalid JSON") from error

    def photo_record(self, actor, listing, photo_id, size):
        return self._request("POST", "rpc/listing_photo", rows={
            "actor": actor, "listing": listing, "photo_id": photo_id, "bytes_count": size,
        })

    def photo_bytes(self, path, content=None):
        if not re.fullmatch(r"[0-9a-f-]{36}/[0-9a-f-]{36}\.jpg", path):
            raise DatabaseRequestError("Invalid photo path.")
        client = self._get_client()
        url = str(client.rest_url).split("/rest/v1")[0] + "/storage/v1/object/listing-photos/" + path
        return self._photo_request(url, content)

    def _photo_request(self, url, content):
        headers = dict(self._get_client().postgrest.headers)
        headers["Content-Type"] = "image/jpeg"
        try:
            result = httpx.request("GET" if content is None else "POST", url, headers=headers,
                                   content=content, timeout=4)
            result.raise_for_status()
            return result.content
        except httpx.HTTPError as error:
            raise DatabaseRequestError("Photo storage unavailable.") from error

    def operation(self, procedure, actor, op, target, data):
        return self._request("POST", "rpc/" + procedure, rows={
            "actor": actor, "op": op, "target": target, "data": data,
        })

    def push_commands(self, actor, resource, commands):
        return self._request("POST", "rpc/push_market_commands", rows={
            "actor_id": actor, "resource_name": resource, "commands": commands,
        })

    def full_sync(self, actor, resources, since, offset, limit):
        return self._request("POST", "rpc/pilot_full", rows={
            "actor": actor, "resources": resources, "changed": since,
            "skip_rows": offset, "take_rows": limit,
        })

    def pilot_pull(self, actor, table, since, offset, limit):
        return self._request("POST", "rpc/pilot_pull", rows={
            "actor": actor, "resource": table, "changed": since,
            "skip_rows": offset, "take_rows": limit,
        })

    def select(self, table, params):
        return self._request("GET", table, params=params)

    def count(self, table, params):
        return self._request("HEAD", table, params=params, prefer="count=exact", count=True)

    def resolve_google_account(self, subject):
        return self._request("POST", "rpc/resolve_google_account", rows={"google_subject": subject})

    def pull_exchange_records(self, actor_uuid, table, since, offset, limit):
        return self._request("POST", "rpc/pull_exchange_records", rows={
            "actor_uuid": actor_uuid, "record_table": table, "changed_since": since,
            "row_offset": offset, "row_limit": limit,
        })

    def link_offer(self, actor_uuid, request_uuid, offer_uuid):
        return self._request("POST", "rpc/link_marketplace_offer", rows={
            "actor_uuid": actor_uuid, "requested_uuid": request_uuid, "linked_offer_uuid": offer_uuid,
        })

    def send_message(self, actor_uuid, conversation_uuid, message_uuid, body):
        return self._request("POST", "rpc/send_marketplace_message", rows={
            "actor_uuid": actor_uuid, "thread_uuid": conversation_uuid,
            "message_uuid": message_uuid, "message_body": body,
        })

    def open_conversation(self, actor_uuid, offer_uuid):
        return self._request("POST", "rpc/open_marketplace_conversation", rows={
            "actor_uuid": actor_uuid, "listing_uuid": offer_uuid,
        })

    def mark_message_read(self, actor_uuid, message_uuid):
        return self._request("POST", "rpc/mark_marketplace_message_read", rows={
            "actor_uuid": actor_uuid, "message_uuid": message_uuid,
        })

    def act_on_exchange(self, actor_uuid, target_uuid, operation, exchange_uuid=None):
        return self._request("POST", "rpc/act_on_marketplace_exchange", rows={
            "actor_uuid": actor_uuid, "target_uuid": target_uuid, "operation": operation,
            "new_exchange_uuid": exchange_uuid,
        })

    def accept_policy(self, account_uuid, policy_uuid):
        return self._request("POST", "rpc/accept_marketplace_policy", rows={
            "actor_uuid": account_uuid, "accepted_policy_uuid": policy_uuid,
        })

    def renew_offer(self, actor_uuid, offer_uuid, expected_expiry, days):
        return self._request("POST", "rpc/renew_marketplace_offer", rows={
            "actor_uuid": actor_uuid, "listing_uuid": offer_uuid,
            "expected_expiry": expected_expiry, "expiry_days": days,
        })

    def submit_review(self, actor_uuid, exchange_uuid, rating, body):
        return self._request("POST", "rpc/submit_marketplace_review", rows={
            "actor_uuid": actor_uuid, "reviewed_exchange_uuid": exchange_uuid,
            "review_rating": rating, "review_body": body,
        })

    def insert_once(self, table, rows):
        return self._request(
            "POST",
            table,
            params={"on_conflict": "uuid", "select": "uuid"},
            rows=rows,
            prefer="resolution=ignore-duplicates,return=representation",
        )

    def update_owned_listings(self, table, owner_uuid, changes):
        return self._request(
            "POST",
            "rpc/sync_owned_listing_changes",
            rows={"listing_table": table, "contributor_uuid": owner_uuid, "changes": changes},
        )


def create_database():
    return SupabaseRestDatabase(get_supabase(require_server_key=True))
