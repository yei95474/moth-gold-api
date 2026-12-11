import base64
import json
import os
import threading
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv
from supabase import ClientOptions, create_client

from .errors import DatabaseConfigurationError

_DOTENV_LOCK = threading.Lock()
_DOTENV_LOADED = False

_CLIENT_CACHE = {}
_CLIENT_CACHE_LOCK = threading.Lock()

DB_REQUEST_SEMAPHORE = threading.BoundedSemaphore(6)

_DROPPED_CONNECTION_ERRORS = (
    httpx.TransportError,
    ConnectionError,
    TimeoutError,
)


def _load_env_once():
    global _DOTENV_LOADED
    with _DOTENV_LOCK:
        if not _DOTENV_LOADED:
            load_dotenv(override=False)
            _DOTENV_LOADED = True


def _is_server_key(key):
    if not key:
        return False
    if key.startswith("sb_publishable_"):
        return False
    if key.startswith("sb_secret_"):
        return True

    parts = key.split(".")
    if len(parts) != 3:
        return False

    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return False

    return isinstance(payload, dict) and payload.get("role") == "service_role"


def get_supabase(require_server_key=False):
    """Return a cached Supabase client for (SUPABASE_URL, SUPABASE_KEY)."""
    _load_env_once()
    url = os.environ.get("SUPABASE_URL", "").strip()
    key = os.environ.get("SUPABASE_KEY", "").strip()

    if not url and not key:
        raise DatabaseConfigurationError("SUPABASE_URL and SUPABASE_KEY are missing.")
    if not url:
        raise DatabaseConfigurationError("SUPABASE_URL is missing.")
    if not key:
        raise DatabaseConfigurationError("SUPABASE_KEY is missing.")

    parsed_url = urlsplit(url)
    if parsed_url.hostname in {"supabase.com", "www.supabase.com"} or parsed_url.path.startswith("/dashboard/"):
        raise DatabaseConfigurationError("SUPABASE_URL must be the project API URL.")

    if require_server_key and not _is_server_key(key):
        raise DatabaseConfigurationError("SUPABASE_KEY must be a server service_role key.")

    cache_key = (url, key)
    with _CLIENT_CACHE_LOCK:
        client = _CLIENT_CACHE.get(cache_key)
        if client is None:
            timeout = httpx.Timeout(timeout=0.75, connect=0.25)
            if key.startswith(("sb_secret_", "sb_publishable_")):
                rest_url = url.rstrip("/") + "/rest/v1"
                headers = {"apikey": key}
                session = httpx.Client(http2=False, base_url=rest_url, headers=headers, timeout=timeout)
                client = SimpleNamespace(
                    rest_url=rest_url,
                    postgrest=SimpleNamespace(headers=headers, session=session),
                )
                _CLIENT_CACHE[cache_key] = client
                return client
            options = ClientOptions(postgrest_client_timeout=timeout)
            client = create_client(url, key, options=options)
            old_session = client.postgrest.session
            client.postgrest.session = httpx.Client(
                http2=False,
                base_url=str(old_session.base_url),
                headers=dict(old_session.headers),
                timeout=timeout,
            )
            old_session.close()
            _CLIENT_CACHE[cache_key] = client
        return client


def execute_read(operation):
    """Run a read operation behind the shared 6-slot gate, retrying a dropped read once."""
    last_error = None
    for attempt in range(2):
        with DB_REQUEST_SEMAPHORE:
            try:
                return operation()
            except _DROPPED_CONNECTION_ERRORS as error:
                last_error = error
                if attempt == 1:
                    raise
    raise last_error


def execute_write(operation):
    """Run a write operation behind the shared 6-slot gate; never retry."""
    with DB_REQUEST_SEMAPHORE:
        return operation()
