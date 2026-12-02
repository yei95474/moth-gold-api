import os

import requests

from .errors import DatabaseConfigurationError, DatabaseRequestError


class SupabaseRestDatabase:
    def __init__(self, url, service_role_key):
        self.base_url = url.rstrip("/") + "/rest/v1"
        self.service_role_key = service_role_key

    def _request(self, method, table, params=None, rows=None, prefer=None):
        headers = {
            "apikey": self.service_role_key,
            "Authorization": "Bearer " + self.service_role_key,
            "Accept": "application/json",
        }
        if rows is not None:
            headers["Content-Type"] = "application/json"
            headers["Prefer"] = prefer or "return=representation"

        try:
            result = requests.request(
                method,
                self.base_url + "/" + table,
                params=params,
                json=rows,
                headers=headers,
                timeout=(0.25, 0.75),
            )
            result.raise_for_status()
            return result.json() if result.content else []
        except requests.RequestException as error:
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


def create_database():
    url = os.environ.get("SUPABASE_URL", "").strip()
    service_role_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not service_role_key:
        raise DatabaseConfigurationError(
            "SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be configured"
        )
    return SupabaseRestDatabase(url, service_role_key)
