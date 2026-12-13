import base64
import binascii
import json
import os
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from .errors import ApiError

_auth_client = httpx.Client(timeout=httpx.Timeout(2.0, connect=1.0), follow_redirects=False)


def _invalid_session():
    return ApiError(401, "UNAUTHORIZED", "A valid Google sign-in session is required.")


def _jwt_claims(token):
    try:
        header, payload, signature = token.split(".")
        if not all((header, payload, signature)):
            raise ValueError("Incomplete access token")
        data = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        claims = json.loads(data)
    except (ValueError, UnicodeDecodeError, binascii.Error) as error:
        raise _invalid_session() from error
    if not isinstance(claims, dict):
        raise _invalid_session()
    return claims


def verified_google_subject(token):
    # Decoded claims are only used after the configured Auth server validates the token.
    claims = _jwt_claims(token)
    origin = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    publishable_key = os.environ.get("SUPABASE_AUTH_PUBLISHABLE_KEY", "").strip()
    url = urlsplit(origin)
    if not origin or url.scheme != "https" or not url.hostname or url.username or url.password or (
        url.path or url.query or url.fragment
    ) or not publishable_key.startswith("sb_publishable_"):
        raise ApiError(503, "CONFIGURATION_ERROR", "Google sign-in is temporarily unavailable.")
    issuer = origin + "/auth/v1"
    if claims.get("iss") != issuer or claims.get("role") != "authenticated":
        raise _invalid_session()
    try:
        result = _auth_client.get(issuer + "/user", headers={
            "apikey": publishable_key, "Authorization": "Bearer " + token,
        })
    except httpx.RequestError as error:
        raise ApiError(503, "DATABASE_UNAVAILABLE", "Sign-in verification is temporarily unavailable.") from error
    if result.status_code in {400, 401, 403, 404}:
        raise _invalid_session()
    if not result.is_success:
        raise ApiError(503, "DATABASE_UNAVAILABLE", "Sign-in verification is temporarily unavailable.")
    try:
        user = result.json()
        if not isinstance(user, dict) or UUID(user.get("id")) != UUID(claims.get("sub")):
            raise ValueError("Unmatched Auth user")
    except (TypeError, ValueError, AttributeError, UnicodeDecodeError) as error:
        raise _invalid_session() from error

    methods = claims.get("amr")
    identities = user.get("identities")
    if (not isinstance(methods, list) or not any(isinstance(item, dict) and item.get("method") == "oauth"
                                                for item in methods)
            or not isinstance(identities, list) or len(identities) != 1
            or not isinstance(identities[0], dict) or identities[0].get("provider") != "google"):
        raise _invalid_session()
    identity = identities[0].get("identity_data")
    subject = identity.get("sub") if isinstance(identity, dict) else None
    if not isinstance(subject, str) or not subject or len(subject) > 255:
        raise _invalid_session()
    return subject
