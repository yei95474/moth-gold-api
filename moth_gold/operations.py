"""Explicit operation contracts. Database transactions enforce live roles and ownership."""
from .auth import _session_account_uuid
from .errors import ApiError
from .sync import _time, _uuid

MARKET = {
    "block": "", "unblock": "", "report": "uuid type reason",
    "claim": "", "dismiss": "reason", "remove": "reason",
    "suspend": "reason", "reinstate": "reason",
}
PILOT = {
    "category": "name active", "expiry": "days", "role": "role", "support": "",
    "publish": "type title body version", "backup": "status", "deletion": "source",
    "process": "status note",
}
OPTIONAL = {
    "review": {"body"}, "report": {"details"}, "deletion": {"reason"}, "process": {"retentionUntil"},
    "backup": {"scheduledAt", "reference", "records", "photos", "notes"},
}
READS = {"inbox", "replies", "evidence"}


def run(db, authorization, op, target, body, read=False):
    if (op not in READS if read else op not in MARKET and op not in PILOT):
        raise ApiError(404, "NOT_FOUND", "Unknown operation.")
    actor = _session_account_uuid(db, authorization or "")
    validate(op, body)
    action = "pilot_action" if op in PILOT else "market_action"
    result = db.operation(action, actor, op, _uuid(target), body)
    if result is None:
        raise ApiError(403, "FORBIDDEN", "Operation unavailable for this account or record.")
    return result


def validate(op, body):
    extra = {"area": "name active", "profile": "name", "consent": "purpose active",
             "send": "body", "review": "rating", "reply": "offerUuid"}
    required = set((MARKET | PILOT | extra).get(op, "").split())
    if not isinstance(body, dict) or not required <= body.keys() <= required | OPTIONAL.get(op, set()):
        raise ApiError(400, "INVALID_REQUEST", "Unexpected or missing fields.")
    for key, value in body.items():
        if key in {"uuid", "offerUuid"}:
            body[key] = _uuid(value)
        elif key in {"retentionUntil", "scheduledAt"}:
            body[key] = _time(value, key).isoformat()
        elif key == "rating":
            if type(value) is not int or not 1 <= value <= 5:
                raise ApiError(400, "INVALID_REQUEST", "Invalid rating.")
        elif key == "active":
            if type(value) is not bool:
                raise ApiError(400, "INVALID_REQUEST", "Expected a boolean.")
        elif key in {"days", "records", "photos"}:
            if type(value) is not int or not 0 <= value <= 2147483647:
                raise ApiError(400, "INVALID_REQUEST", "Expected a nonnegative integer.")
        elif not isinstance(value, str) or not value.strip() or len(value) > 10000 or "\x00" in value:
            raise ApiError(400, "INVALID_REQUEST", "Invalid text.")
    if len(body.get("body", "")) > {"review": 1000, "send": 5000}.get(op, 10000):
        raise ApiError(400, "INVALID_REQUEST", "Text is too long.")
    if op == "profile" and (len(body["name"]) > 60 or "@" in body["name"] or
                            sum(ch.isdigit() for ch in body["name"]) >= 7):
        raise ApiError(400, "INVALID_REQUEST", "Use a display name without contact details.")
    if op == "backup" and body["status"] == "scheduled" and "scheduledAt" not in body:
        raise ApiError(400, "INVALID_REQUEST", "A schedule is required.")
