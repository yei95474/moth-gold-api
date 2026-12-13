"""The single server-side contract for syncable tables."""

COMMON = {"uuid", "created_at", "updated_at", "archived_at"}


def _table(columns, parents=(), read="contributor", write="contributor"):
    return {"columns": set(columns) | COMMON, "parents": tuple(parents), "read": read, "write": write}


TABLES = {
    "account": _table(["display_name", "pilot_area_uuid", "account_role", "account_status", "eligibility", "eligibility_verified_at", "eligibility_verified_by", "suspended_at"], read="guest", write="self"),
    "credential": _table(["account_uuid", "provider", "provider_subject", "email", "email_verified_at"], ("account",), read="self", write="self"),
    "consent": _table(["account_uuid", "purpose", "granted", "granted_at", "revoked_at", "policy_uuid", "notice_version"], ("account", "policy"), read="self", write="self"),
    "policy": _table(["policy_type", "title", "body", "version", "effective_at", "published_at", "published_by"], read="guest", write="administrator"),
    "policy_acceptance": _table(["account_uuid", "policy_uuid", "policy_version", "accepted_at"], ("account", "policy"), read="self", write="self"),
    "pilot_area": _table(["name", "description", "is_active"], read="guest", write="administrator"),
    "staff_role_assignment": _table(["account_uuid", "assigned_role", "assigned_by", "assigned_at", "revoked_at"], ("account",), read="system_administrator", write="system_administrator"),
    "category": _table(["name", "description", "is_active", "rank"], read="guest", write="administrator"),
    "setting": _table(["feature", "name", "value", "updated_by"], read="administrator", write="administrator"),
    "backup_run": _table(["status", "scheduled_at", "started_at", "finished_at", "scope", "storage_ref", "records_checked", "photos_checked", "verified_by", "verified_at", "notes"], read="system_administrator", write="system_administrator"),
    "account_deletion_request": _table(["account_uuid", "source", "status", "reason", "requested_at", "assigned_to", "verified_by", "verified_at", "processed_by", "processed_at", "retention_until", "resolution_note"], ("account",), read="self", write="self"),
    "photo": _table(["offer_uuid", "storage_path", "content_type", "byte_size", "caption", "rank"], ("offer",), read="contributor", write="contributor"),
    "offer": _table(["owner_uuid", "category_uuid", "pilot_area_uuid", "kind", "title", "description", "price_amount", "currency_code", "status", "published_at", "expires_at", "renewed_at", "closed_at", "completed_at", "completed_exchange_uuid", "removed_at", "removed_by"], ("account", "category", "pilot_area"), read="guest", write="self"),
    "request": _table(["owner_uuid", "category_uuid", "pilot_area_uuid", "title", "description", "status", "expires_at", "closed_at", "last_reply_at", "removed_at", "removed_by"], ("account", "category", "pilot_area"), read="contributor", write="self"),
    "request_reply": _table(["request_uuid", "offer_uuid", "responder_uuid", "note", "status", "withdrawn_at", "removed_at", "removed_by"], ("request", "offer", "account"), read="contributor", write="self"),
    "conversation": _table(["offer_uuid", "owner_uuid", "participant_uuid", "status", "last_message_at", "closed_at"], ("offer", "account"), read="participant", write="participant"),
    "message": _table(["conversation_uuid", "body", "read_at", "edited_at"], ("conversation",), read="participant", write="participant"),
    "exchange": _table(["conversation_uuid", "offer_uuid", "offer_kind", "status", "opened_at", "completed_at", "cancelled_at", "cancel_reason"], ("conversation", "offer"), read="participant", write="participant"),
    "exchange_confirmation": _table(["exchange_uuid", "participant_uuid", "confirmed_at"], ("exchange", "account"), read="participant", write="participant"),
    "review": _table(["exchange_uuid", "reviewer_uuid", "subject_uuid", "rating", "body", "published_at"], ("exchange", "account"), read="contributor", write="participant"),
    "report": _table(["reporter_uuid", "target_type", "target_uuid", "reason_code", "details", "status", "assigned_to", "resolved_by", "resolved_at", "resolution_note"], ("account",), read="reporter_or_moderator", write="contributor"),
    "moderation_action": _table(["report_uuid", "target_type", "target_uuid", "action_type", "reason", "note", "moderator_uuid", "action_at"], ("account",), read="moderator", write="moderator"),
    "account_block": _table(["blocker_uuid", "blocked_uuid", "reason", "blocked_at"], ("account",), read="self", write="self"),
}


# Lifecycle commands never accept arbitrary database columns.
COMMANDS = {
    "account": {"profile"}, "consent": {"consent"}, "policy": {"publish"},
    "policy_acceptance": {"accept"}, "pilot_area": {"area"},
    "staff_role_assignment": {"role"}, "category": {"category"},
    "setting": {"expiry", "support"}, "backup_run": {"backup"},
    "account_deletion_request": {"deletion", "process"},
    "request_reply": {"reply"}, "conversation": {"conversation"},
    "message": {"send", "read"}, "exchange": {"open", "cancel"},
    "exchange_confirmation": {"confirm"}, "review": {"review"},
    "report": {"report", "claim"}, "moderation_action": {"dismiss", "remove", "suspend", "reinstate"},
    "account_block": {"block", "unblock"},
}


def get_table(name):
    return TABLES.get(name)
