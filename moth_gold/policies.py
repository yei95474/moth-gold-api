from datetime import datetime, timezone

from .errors import ApiError

PUBLIC_POLICY_TYPES = ("privacy_notice", "community_rules", "terms", "support_contact")


def current_policy(database, policy_type):
    if policy_type not in PUBLIC_POLICY_TYPES:
        raise ApiError(404, "NOT_FOUND", "The requested policy was not found.")
    now = datetime.now(timezone.utc).isoformat()
    rows = database.select("policy", [
        ("select", "uuid,policy_type,title,body,version,effective_at,published_at"),
        ("policy_type", "eq." + policy_type),
        ("archived_at", "is.null"),
        ("published_at", "lte." + now),
        ("or", f"(effective_at.is.null,effective_at.lte.{now})"),
        ("order", "published_at.desc,uuid.asc"),
        ("limit", "1"),
    ])
    if not rows:
        raise ApiError(404, "NOT_FOUND", "The requested policy was not found.")
    return rows[0]
