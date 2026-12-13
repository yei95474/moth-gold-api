from datetime import datetime, timezone

from .errors import ApiError
from .listings import _page_args, _text, _uuid


def submit_review(database, actor_uuid, exchange_uuid, payload):
    exchange_uuid = _uuid(exchange_uuid, "exchange UUID")
    if not isinstance(payload, dict) or payload.keys() - {"rating", "body"}:
        raise ApiError(400, "INVALID_REQUEST", "Provide a rating and optional review text.")
    rating = payload.get("rating")
    if type(rating) is not int or not 1 <= rating <= 5:
        raise ApiError(400, "INVALID_REQUEST", "Rating must be a whole number from 1 to 5.")
    body = payload.get("body")
    if body is not None:
        body = _text(body, "body", 1000)
    result = database.submit_review(actor_uuid, exchange_uuid, rating, body)
    if result is None:
        raise ApiError(403, "FORBIDDEN", "A completed exchange between participants is required.")
    return {"uuid": result}


def list_member_reviews(database, member_uuid, args):
    member_uuid = _uuid(member_uuid, "member UUID")
    page, page_size, offset = _page_args(args)
    items = database.select("review", [
        ("select", "uuid,reviewer_uuid,subject_uuid,rating,body,published_at"),
        ("subject_uuid", "eq." + member_uuid),
        ("archived_at", "is.null"),
        ("published_at", "lte." + datetime.now(timezone.utc).isoformat()),
        ("order", "published_at.desc,uuid.asc"),
        ("limit", str(page_size)),
        ("offset", str(offset)),
    ])
    return {"items": items, "page": page, "pageSize": page_size}
