from datetime import datetime, timezone
from uuid import UUID

from .errors import ApiError
from .table_registry import TABLES, get_table

MAX_SYNC_ROWS = 100
MAX_SYNC_OFFSET = 5000

# These predicates use columns on the row itself. Tables that require participant
# or delegated access need their own policy before they can be paged safely.
_OWNER_COLUMNS = {
    "account": "uuid",
    "account_block": "blocker_uuid",
    "account_deletion_request": "account_uuid",
    "consent": "account_uuid",
    "offer": "owner_uuid",
    "policy_acceptance": "account_uuid",
    "request": "owner_uuid",
    "request_reply": "responder_uuid",
}


def _uuid(value, field="uuid"):
    try:
        return str(UUID(value))
    except (TypeError, ValueError, AttributeError) as error:
        raise ApiError(400, "INVALID_REQUEST", f"{field} must be a valid UUID.") from error


def _time(value, field="updated_at"):
    if not isinstance(value, str):
        raise ApiError(400, "INVALID_REQUEST", f"{field} must be an ISO timestamp.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("Timezone is required")
        return parsed.astimezone(timezone.utc)
    except ValueError as error:
        raise ApiError(400, "INVALID_REQUEST", f"{field} must be an ISO timestamp.") from error


def _table(name):
    table = get_table(name)
    if not table:
        raise ApiError(404, "SYNC_TABLE_NOT_FOUND", "The requested sync table was not found.")
    return table


def _role(account, *roles):
    return account.get("account_role") in roles


def _visible(name, row, account):
    policy = TABLES[name]["read"]
    owner = account.get("uuid")
    if policy == "guest":
        return name in {"policy", "category", "pilot_area"} or (
            row.get("status") in {"active", "open"} and not row.get("archived_at")
        )
    if policy == "administrator":
        return _role(account, "administrator", "system_administrator")
    if policy == "system_administrator":
        return _role(account, "system_administrator")
    if policy == "moderator":
        return _role(account, "moderator", "administrator", "system_administrator")
    if policy == "participant":
        return any(row.get(key) == owner for key in (
            "owner_uuid", "account_uuid", "created_by", "reporter_uuid",
            "blocker_uuid", "reviewer_uuid", "responder_uuid",
            "participant_uuid", "assigned_to",
        ))
    if policy == "reporter_or_moderator":
        return row.get("reporter_uuid") == owner or _role(account, "moderator", "administrator", "system_administrator")
    return any(row.get(key) == owner for key in (
        "owner_uuid", "account_uuid", "created_by", "reporter_uuid",
        "blocker_uuid", "reviewer_uuid", "responder_uuid",
    ))


def _public_row(table, row):
    return {column: value for column, value in row.items() if column in table["columns"]}


def pull(database, name, account, since=None, page=1, page_size=50):
    table = _table(name)
    offset = (page - 1) * page_size
    if page < 1 or page_size < 1 or page_size > MAX_SYNC_ROWS or offset > MAX_SYNC_OFFSET:
        raise ApiError(400, "INVALID_REQUEST", "Invalid sync page or page size.")
    owner_column = _OWNER_COLUMNS.get(name)
    if _role(account, "system_administrator") and table["read"] in {"administrator", "system_administrator"}:
        filters = []
    elif owner_column and _role(account, "contributor"):
        filters = [(owner_column, "eq." + _uuid(account.get("uuid"), "account uuid"))]
    else:
        raise ApiError(403, "FORBIDDEN", "This table has no contributor sync scope.")
    if since is not None:
        filters.append(("updated_at", "gt." + _time(since, "since").isoformat()))
    total = database.count(name, [("select", "uuid"), *filters])
    rows = database.select(name, [
        ("select", ",".join(sorted(table["columns"]))),
        *filters,
        ("order", "updated_at.asc,uuid.asc"),
        ("limit", str(page_size)), ("offset", str(offset)),
    ])
    return {
        "table": name, "items": [_public_row(table, row) for row in rows], "page": page,
        "pageSize": page_size, "hasMore": offset + len(rows) < total, "total": total,
    }


def _missing_parents(database, name, row):
    missing = []
    for parent in TABLES[name]["parents"]:
        key = f"{parent}_uuid"
        if row.get(key):
            found = database.select(parent, [
                ("select", "uuid"), ("uuid", "eq." + row[key]), ("limit", "1")
            ])
            if not found:
                missing.append({"table": parent, "uuid": row[key]})
    return missing


def push(database, name, account, body):
    table = _table(name)
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list) or not items or len(items) > MAX_SYNC_ROWS:
        raise ApiError(400, "INVALID_REQUEST", "A sync batch must contain 1 to 100 items.")
    uuids = []
    for item in items:
        if not isinstance(item, dict):
            raise ApiError(400, "INVALID_REQUEST", "Each sync item must be an object.")
        row_uuid = _uuid(item.get("uuid"))
        if row_uuid in uuids:
            raise ApiError(400, "INVALID_REQUEST", "Sync UUIDs must be unique within a batch.")
        uuids.append(row_uuid)
    current_rows = database.select(name, [
        ("select", "*"), ("uuid", "in.(" + ",".join(uuids) + ")")
    ])
    current = {row["uuid"]: row for row in current_rows}
    accepted, older, orphans = [], [], []
    for item, row_uuid in zip(items, uuids):
        unexpected = set(item) - table["columns"] - {"id"}
        if unexpected:
            raise ApiError(400, "INVALID_REQUEST", "The sync item contains a disallowed column.")
        stored = current.get(row_uuid)
        owner_column = _OWNER_COLUMNS.get(name)
        if stored and (not owner_column or stored.get(owner_column) != account["uuid"]):
            raise ApiError(403, "FORBIDDEN", "You can only write your own rows.")
        missing = _missing_parents(database, name, item)
        if missing:
            orphans.append({"uuid": row_uuid, "missingParents": missing})
            continue
        write_policy = TABLES[name]["write"]
        if write_policy not in {"self", "guest"} and not _visible(name, item, account):
            raise ApiError(403, "FORBIDDEN", "You cannot write this table.")
        if write_policy == "self":
            owner_fields = (
                "owner_uuid", "account_uuid", "created_by", "reporter_uuid",
                "blocker_uuid", "reviewer_uuid", "responder_uuid",
            )
            if any(item.get(field) and item.get(field) != account["uuid"] for field in owner_fields):
                raise ApiError(403, "FORBIDDEN", "You can only write your own rows.")
        incoming = _time(item.get("updated_at") or datetime.now(timezone.utc).isoformat())
        if stored and incoming <= _time(stored["updated_at"]):
            older.append(_public_row(table, stored))
            continue
        clean = {key: value for key, value in item.items() if key in table["columns"]}
        clean["uuid"] = row_uuid
        clean["created_by"] = stored.get("created_by", account["uuid"]) if stored else account["uuid"]
        clean["updated_at"] = incoming.isoformat()
        accepted.append(clean)
    if accepted:
        database.upsert_rows(name, accepted)
    return {
        "table": name,
        "accepted": [_public_row(table, row) for row in accepted],
        "older": older,
        "orphans": orphans,
    }
