import hmac
import json
import os
from uuid import UUID

from .errors import ApiError
from .google_auth import verified_google_subject


def _session_account_uuid(database, authorization):
    scheme, separator, token = authorization.partition(" ")
    token = token.strip()
    if (
        not separator
        or scheme.lower() != "bearer"
        or not token
        or not token.isascii()
    ):
        raise ApiError(401, "UNAUTHORIZED", "A valid bearer token is required.")

    if "." in token:
        subject = verified_google_subject(token)
        account_uuid = database.resolve_google_account(subject)
        if account_uuid is None:
            raise ApiError(403, "FORBIDDEN", "This Google account has not been linked to a marketplace account.")
        return account_uuid

    if os.environ.get("VERCEL_ENV") == "production":
        raise ApiError(401, "UNAUTHORIZED", "A valid Google sign-in session is required.")
    try:
        sessions = json.loads(os.environ.get("SESSION_TOKENS", "{}"))
    except json.JSONDecodeError as error:
        raise RuntimeError("SESSION_TOKENS must contain a JSON object") from error

    if not isinstance(sessions, dict):
        raise RuntimeError("SESSION_TOKENS must contain a JSON object")

    account_uuid = None
    for configured_token, configured_account in sessions.items():
        if (
            isinstance(configured_token, str)
            and configured_token.isascii()
            and hmac.compare_digest(token, configured_token)
        ):
            account_uuid = configured_account

    try:
        return str(UUID(account_uuid))
    except (TypeError, ValueError, AttributeError) as error:
        raise ApiError(401, "UNAUTHORIZED", "The bearer token is not recognized.") from error


def require_contributor(database, authorization_header, *, sync=False):
    account_uuid = _session_account_uuid(database, authorization_header or "")

    account_rows = database.select(
        "account",
        [
            ("select", "uuid,account_role,account_status,eligibility,pilot_area_uuid"),
            ("uuid", "eq." + account_uuid),
            ("archived_at", "is.null"),
            ("limit", "1"),
        ],
    )
    if not account_rows:
        raise ApiError(401, "UNAUTHORIZED", "The bearer token is not recognized.")

    account = account_rows[0]
    if account.get("account_status") != "active":
        raise ApiError(403, "FORBIDDEN", "This account cannot access marketplace features.")
    if sync and account.get("account_role") in {"administrator", "moderator", "system_administrator"}:
        return account
    if (
        account.get("account_role") != "contributor"
        or account.get("eligibility") != "verified"
    ):
        raise ApiError(403, "FORBIDDEN", "Contributor access is required.")
    return account


def require_staff(database, authorization_header, *roles):
    account_uuid = _session_account_uuid(database, authorization_header or "")
    rows = database.select("account", [
        ("select", "uuid,account_role,account_status,eligibility,pilot_area_uuid"),
        ("uuid", "eq." + account_uuid), ("archived_at", "is.null"), ("limit", "1"),
    ])
    if not rows or rows[0].get("account_status") != "active":
        raise ApiError(401, "UNAUTHORIZED", "The bearer token is not recognized.")
    if rows[0].get("account_role") not in roles:
        raise ApiError(403, "FORBIDDEN", "Staff access is required.")
    return rows[0]
