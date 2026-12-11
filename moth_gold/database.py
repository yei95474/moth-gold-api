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

    def _request(self, method, table, params=None, rows=None, prefer=None):
        client = self._get_client()
        postgrest = client.postgrest
        headers = dict(postgrest.headers)
        headers["Accept"] = "application/json"
        if rows is not None:
            headers["Content-Type"] = "application/json"
            headers["Prefer"] = prefer or "return=representation"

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
            return result.json() if result.content else []

        try:
            if method == "GET":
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

    def select(self, table, params):
        return self._request("GET", table, params=params)

    def insert_once(self, table, rows):
        return self._request(
            "POST",
            table,
            params={"on_conflict": "uuid"},
            rows=rows,
            prefer="resolution=ignore-duplicates,return=representation",
        )

    def upsert_rows(self, table, rows):
        return self._request(
            "POST",
            table,
            params={"on_conflict": "uuid"},
            rows=rows,
            prefer="resolution=merge-duplicates,return=representation",
        )


def create_database():
    return SupabaseRestDatabase(get_supabase(require_server_key=True))
