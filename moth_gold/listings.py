from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from uuid import UUID

from .errors import ApiError

MAX_PAGE_SIZE = 50
MAX_PAGE_OFFSET = 5000
MAX_BATCH_SIZE = 50

OFFER_COLUMNS = (
    "uuid,owner_uuid,category_uuid,pilot_area_uuid,kind,title,description,"
    "price_amount,currency_code,status,published_at,expires_at,created_at"
)
REQUEST_COLUMNS = (
    "uuid,owner_uuid,category_uuid,pilot_area_uuid,title,description,"
    "status,expires_at,created_at"
)


def _integer(value, name, minimum, maximum):
    try:
        result = int(value)
    except (TypeError, ValueError) as error:
        raise ApiError(400, "INVALID_REQUEST", f"{name} must be a whole number.") from error
    if str(result) != str(value) or result < minimum or result > maximum:
        raise ApiError(400, "INVALID_REQUEST", f"{name} is outside the allowed range.")
    return result


def _page_args(args):
    page = _integer(args.get("page", "1"), "page", 1, MAX_PAGE_OFFSET + 1)
    page_size = _integer(args.get("pageSize", "20"), "pageSize", 1, MAX_PAGE_SIZE)
    offset = (page - 1) * page_size
    if offset > MAX_PAGE_OFFSET:
        raise ApiError(400, "INVALID_REQUEST", "The requested page is too far ahead.")
    return page, page_size, offset


def _uuid(value, field):
    try:
        return str(UUID(value))
    except (TypeError, ValueError, AttributeError) as error:
        raise ApiError(400, "INVALID_REQUEST", f"{field} must be a valid UUID.") from error


def _text(value, field, maximum):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise ApiError(400, "INVALID_REQUEST", f"{field} must contain 1 to {maximum} characters.")
    return value.strip()


def _batch_items(body):
    if not isinstance(body, dict) or not isinstance(body.get("items"), list):
        raise ApiError(400, "INVALID_REQUEST", "The request must include an items array.")
    items = body["items"]
    if not items or len(items) > MAX_BATCH_SIZE:
        raise ApiError(400, "INVALID_REQUEST", "A batch must contain 1 to 50 items.")
    return items


def _validate_categories(database, items):
    category_uuids = sorted({item["category_uuid"] for item in items})
    categories = database.select(
        "category",
        [
            ("select", "uuid"),
            ("uuid", "in.(" + ",".join(category_uuids) + ")"),
            ("is_active", "eq.true"),
            ("archived_at", "is.null"),
        ],
    )
    active = {row["uuid"] for row in categories}
    if active != set(category_uuids):
        raise ApiError(400, "INVALID_REQUEST", "Every item must use an active category.")


def _expiry_days(database):
    rows = database.select(
        "setting",
        [
            ("select", "value"),
            ("feature", "eq.marketplace"),
            ("name", "eq.listing_expiry_days"),
            ("archived_at", "is.null"),
            ("limit", "1"),
        ],
    )
    if not rows:
        raise ApiError(503, "CONFIGURATION_ERROR", "Listing expiry is not configured.")
    days = rows[0].get("value")
    try:
        days = int(days)
        if days < 1 or days > timedelta.max.days:
            raise ValueError
    except (TypeError, ValueError) as error:
        raise ApiError(503, "CONFIGURATION_ERROR", "Listing expiry is not configured.") from error
    return days


def _require_current_policy_acceptance(database, account_uuid):
    now = datetime.now(timezone.utc).isoformat()
    policies = database.select(
        "policy",
        [
            ("select", "uuid,policy_type,published_at"),
            ("policy_type", "in.(terms,community_rules)"),
            ("published_at", "lte." + now),
            ("or", f"(effective_at.is.null,effective_at.lte.{now})"),
            ("archived_at", "is.null"),
            ("order", "published_at.desc,uuid.asc"),
        ],
    )
    current_by_type = {}
    for policy in policies:
        current_by_type.setdefault(policy["policy_type"], policy["uuid"])
    required_types = {"terms", "community_rules"}
    if set(current_by_type) != required_types:
        raise ApiError(503, "CONFIGURATION_ERROR", "Required community policies are not published.")

    accepted = database.select(
        "policy_acceptance",
        [
            ("select", "policy_uuid"),
            ("account_uuid", "eq." + account_uuid),
            ("policy_uuid", "in.(" + ",".join(current_by_type.values()) + ")"),
            ("archived_at", "is.null"),
        ],
    )
    accepted_uuids = {row["policy_uuid"] for row in accepted}
    if not set(current_by_type.values()).issubset(accepted_uuids):
        raise ApiError(403, "FORBIDDEN", "Accept the current community rules and terms first.")


def _owned_identity(account):
    if not account.get("pilot_area_uuid"):
        raise ApiError(403, "FORBIDDEN", "This account is not assigned to a pilot area.")
    return {
        "owner_uuid": account["uuid"],
        "pilot_area_uuid": account["pilot_area_uuid"],
        "created_by": account["uuid"],
    }


def _validate_unique_uuids(items):
    if any(not isinstance(item, dict) for item in items):
        raise ApiError(400, "INVALID_REQUEST", "Each batch item must be an object.")
    uuids = [_uuid(item.get("uuid"), "uuid") for item in items]
    if len(uuids) != len(set(uuids)):
        raise ApiError(400, "INVALID_REQUEST", "Each item in a batch must have a unique UUID.")
    return uuids


def _validate_offer_items(items):
    result = []
    uuids = _validate_unique_uuids(items)
    for item, item_uuid in zip(items, uuids):
        kind = item.get("kind")
        if not isinstance(kind, str) or kind not in {"good", "service"}:
            raise ApiError(400, "INVALID_REQUEST", "kind must be good or service.")
        price = item.get("price_amount")
        if price is not None:
            if isinstance(price, bool):
                raise ApiError(400, "INVALID_REQUEST", "price_amount must be a non-negative amount.")
            try:
                price = Decimal(str(price))
            except (InvalidOperation, ValueError) as error:
                raise ApiError(400, "INVALID_REQUEST", "price_amount must be a non-negative amount.") from error
            if not price.is_finite() or price < 0 or price.as_tuple().exponent < -2:
                raise ApiError(400, "INVALID_REQUEST", "price_amount must be a non-negative amount.")
            if price > Decimal("9999999999.99"):
                raise ApiError(400, "INVALID_REQUEST", "price_amount is too large.")
            price = format(price, ".2f")
        currency = item.get("currency_code", "PHP")
        if (
            not isinstance(currency, str)
            or len(currency) != 3
            or not currency.isascii()
            or not currency.isalpha()
        ):
            raise ApiError(400, "INVALID_REQUEST", "currency_code must be a three-letter code.")
        result.append(
            {
                "uuid": item_uuid,
                "category_uuid": _uuid(item.get("category_uuid"), "category_uuid"),
                "kind": kind,
                "title": _text(item.get("title"), "title", 200),
                "description": _text(item.get("description"), "description", 5000),
                "price_amount": price,
                "currency_code": currency.upper(),
            }
        )
    return result


def _validate_request_items(items):
    result = []
    uuids = _validate_unique_uuids(items)
    for item, item_uuid in zip(items, uuids):
        result.append(
            {
                "uuid": item_uuid,
                "category_uuid": _uuid(item.get("category_uuid"), "category_uuid"),
                "title": _text(item.get("title"), "title", 200),
                "description": _text(item.get("description"), "description", 5000),
            }
        )
    return result


def create_offers(database, account, body):
    items = _validate_offer_items(_batch_items(body))
    _require_current_policy_acceptance(database, account["uuid"])
    _validate_categories(database, items)
    days = _expiry_days(database)
    now = datetime.now(timezone.utc)
    try:
        expiry = now + timedelta(days=days)
    except OverflowError as error:
        raise ApiError(503, "CONFIGURATION_ERROR", "Listing expiry is not configured.") from error
    identity = _owned_identity(account)
    rows = [
        {
            **item,
            **identity,
            "status": "active",
            "published_at": now.isoformat(),
            "expires_at": expiry.isoformat(),
        }
        for item in items
    ]
    inserted = database.insert_once("offer", rows)
    return len(inserted)


def create_requests(database, account, body):
    items = _validate_request_items(_batch_items(body))
    _require_current_policy_acceptance(database, account["uuid"])
    _validate_categories(database, items)
    days = _expiry_days(database)
    now = datetime.now(timezone.utc)
    try:
        expiry = now + timedelta(days=days)
    except OverflowError as error:
        raise ApiError(503, "CONFIGURATION_ERROR", "Listing expiry is not configured.") from error
    identity = _owned_identity(account)
    rows = [
        {
            **item,
            **identity,
            "status": "open",
            "expires_at": expiry.isoformat(),
        }
        for item in items
    ]
    inserted = database.insert_once("request", rows)
    return len(inserted)


def _valid_filter_uuid(value, name):
    if not value:
        return None
    return _uuid(value, name)


def _read_page(database, table, columns, active_status, args, listing_uuid=None):
    page, page_size, offset = _page_args(args)
    params = [
        ("select", columns),
        ("status", "eq." + active_status),
        ("archived_at", "is.null"),
        ("expires_at", "gt." + datetime.now(timezone.utc).isoformat()),
        ("order", "created_at.desc,uuid.asc"),
        ("limit", str(page_size)),
        ("offset", str(offset)),
    ]
    if listing_uuid is not None:
        params.extend([("uuid", "eq." + listing_uuid), ("removed_at", "is.null")])
    category_uuid = _valid_filter_uuid(args.get("categoryUuid"), "categoryUuid")
    if category_uuid:
        params.append(("category_uuid", "eq." + category_uuid))
    search = args.get("q", "").strip()
    if len(search) > 100:
        raise ApiError(400, "INVALID_REQUEST", "q must be 100 characters or fewer.")
    if search:
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params.append(("title", "ilike.*" + escaped + "*"))

    items = database.select(table, params)
    accounts = {}
    areas = {}
    owner_uuids = sorted({item["owner_uuid"] for item in items})
    area_uuids = sorted(
        {item["pilot_area_uuid"] for item in items if item.get("pilot_area_uuid")}
    )
    if owner_uuids:
        account_rows = database.select(
            "account",
            [
                ("select", "uuid,display_name,account_status"),
                ("uuid", "in.(" + ",".join(owner_uuids) + ")"),
                ("archived_at", "is.null"),
            ],
        )
        accounts = {row["uuid"]: row for row in account_rows}
    if area_uuids:
        area_rows = database.select(
            "pilot_area",
            [
                ("select", "uuid,name,is_active"),
                ("uuid", "in.(" + ",".join(area_uuids) + ")"),
                ("archived_at", "is.null"),
            ],
        )
        areas = {row["uuid"]: row for row in area_rows}

    visible_items = []
    for item in items:
        owner = accounts.get(item["owner_uuid"])
        area_uuid = item.get("pilot_area_uuid")
        area = areas.get(area_uuid) if area_uuid else None
        if not owner or owner.get("account_status") != "active":
            continue
        if not area or not area.get("is_active"):
            continue
        visible_items.append(
            {
                key: value
                for key, value in item.items()
                if key not in {"owner_uuid", "pilot_area_uuid"}
            }
            | {
                "owner": {
                    "uuid": owner["uuid"],
                    "displayName": owner["display_name"],
                },
                "pilotArea": (
                    {"uuid": area["uuid"], "name": area["name"]}
                    if area
                    else None
                ),
            }
        )
    return {
        "items": visible_items,
        "page": page,
        "pageSize": page_size,
    }


def list_offers(database, args):
    return _read_page(database, "offer", OFFER_COLUMNS, "active", args)


def get_public_offer(database, offer_uuid):
    offer_uuid = _uuid(offer_uuid, "offer UUID")
    items = _read_page(database, "offer", OFFER_COLUMNS, "active", {}, listing_uuid=offer_uuid)["items"]
    if not items:
        raise ApiError(404, "NOT_FOUND", "Offer unavailable.")
    return items[0]


def list_requests(database, args):
    return _read_page(database, "request", REQUEST_COLUMNS, "open", args)


def renew_offer(database, actor_uuid, offer_uuid, payload):
    offer_uuid = _uuid(offer_uuid, "offer UUID")
    if not isinstance(payload, dict) or payload.keys() != {"expectedExpiry", "available"} or payload["available"] is not True:
        raise ApiError(400, "INVALID_REQUEST", "Confirm availability and provide the previous expiry.")
    try:
        expiry = datetime.fromisoformat(payload["expectedExpiry"])
        if expiry.utcoffset() is None:
            raise ValueError("Timezone required")
    except (TypeError, ValueError) as error:
        raise ApiError(400, "INVALID_REQUEST", "expectedExpiry must be an ISO timestamp with a timezone.") from error
    days = _expiry_days(database)
    try:
        datetime.now(timezone.utc) + timedelta(days=days)
    except OverflowError as error:
        raise ApiError(503, "CONFIGURATION_ERROR", "Listing expiry is not configured.") from error
    renewed = database.renew_offer(actor_uuid, offer_uuid, expiry.isoformat(), days)
    if renewed is None:
        raise ApiError(403, "FORBIDDEN", "Only your current expired offer in an active category can be renewed.")
    return {"uuid": offer_uuid, "expiresAt": renewed}
