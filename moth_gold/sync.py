from datetime import datetime, timedelta, timezone
from uuid import UUID

from .errors import ApiError
from .listings import _text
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


def _listing_changes(name, body):
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_SYNC_ROWS:
        raise ApiError(400, "INVALID_REQUEST", "A sync batch must contain 1 to 100 items.")
    changes = {}
    latest = datetime.now(timezone.utc) + timedelta(minutes=5)
    for item in items:
        if not isinstance(item, dict):
            raise ApiError(400, "INVALID_REQUEST", "Each sync item must be an object.")
        row_uuid = _uuid(item.get("uuid"))
        if row_uuid in changes:
            raise ApiError(400, "INVALID_REQUEST", "Sync UUIDs must be unique within a batch.")
        action = item.get("action")
        metadata = {"uuid", "updated_at", "action"}
        if name == "offer" and action == "edit":
            editable = {"title": 200, "description": 5000}
            if not metadata < item.keys() <= metadata | editable.keys():
                raise ApiError(400, "INVALID_REQUEST", "Offer edits accept only title and description.")
            payload = {key: _text(item[key], key, limit) for key, limit in editable.items() if key in item}
        elif action == "close" and item.keys() == metadata:
            payload = {}
        else:
            raise ApiError(400, "INVALID_REQUEST", "Unsupported listing change or disallowed column.")
        updated_at = _time(item.get("updated_at"))
        if updated_at > latest:
            raise ApiError(400, "INVALID_REQUEST", "updated_at is too far in the future.")
        changes[row_uuid] = {"uuid": row_uuid, "updated_at": updated_at.isoformat(), "action": action, **payload}
    return changes


def push(database, name, account, body):
    table = _table(name)
    if name not in {"offer", "request"} or not _role(account, "contributor"):
        raise ApiError(403, "FORBIDDEN", "This table does not accept contributor sync writes.")
    changes = _listing_changes(name, body)
    owner_uuid = _uuid(account.get("uuid"), "account uuid")
    params = [
        ("select", ",".join(sorted(table["columns"]))),
        ("uuid", "in.(" + ",".join(changes) + ")"),
        ("owner_uuid", "eq." + owner_uuid),
    ]
    rows = {row["uuid"]: row for row in database.select(name, params) if row["owner_uuid"] == owner_uuid}
    if not changes.keys() <= rows.keys():
        raise ApiError(403, "FORBIDDEN", "You can only change your own existing listings.")

    ready, older, orphans = [], [], []
    candidates = {uuid for uuid, change in changes.items()
                  if _time(change["updated_at"]) > _time(rows[uuid]["updated_at"])}
    parent_refs = {
        "category": {rows[uuid]["category_uuid"] for uuid in candidates if rows[uuid].get("category_uuid")},
        "pilot_area": {rows[uuid]["pilot_area_uuid"] for uuid in candidates if rows[uuid].get("pilot_area_uuid")},
    }
    parents = {
        parent: {row["uuid"] for row in database.select(parent, [
            ("select", "uuid"), ("uuid", "in.(" + ",".join(sorted(refs)) + ")"),
        ])}
        for parent, refs in parent_refs.items() if refs
    }
    now = datetime.now(timezone.utc)
    for uuid, change in changes.items():
        row = rows[uuid]
        if uuid not in candidates:
            older.append(_public_row(table, row))
            continue
        active_status = "active" if name == "offer" else "open"
        if (row.get("status") != active_status or row.get("archived_at") or row.get("removed_at")
                or (change["action"] == "edit" and _time(row["expires_at"]) <= now)):
            raise ApiError(403, "FORBIDDEN", "This listing cannot be changed in its current state.")
        missing = [{"table": parent, "uuid": ref}
                   for parent, found in parents.items()
                   if (ref := row.get(f"{parent}_uuid")) and ref not in found]
        if missing:
            orphans.append({"uuid": uuid, "missingParents": missing})
        else:
            ready.append(change)

    accepted, conflicts = [], []
    if ready:
        written = set(database.update_owned_listings(name, owner_uuid, ready))
        after = {row["uuid"]: row for row in database.select(name, params) if row["owner_uuid"] == owner_uuid}
        for change in ready:
            uuid = change["uuid"]
            row = after.get(uuid)
            if row and uuid in written:
                accepted.append(_public_row(table, row))
            elif row and _time(row["updated_at"]) >= _time(change["updated_at"]):
                older.append(_public_row(table, row))
            else:
                conflicts.append(uuid)
    return {"table": name, "accepted": accepted, "older": older, "orphans": orphans, "conflicts": conflicts}
