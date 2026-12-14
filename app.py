import logging
import os
import hmac
from urllib.parse import urlparse

from flask import Flask, g, request
from flask_cors import CORS
from werkzeug.exceptions import HTTPException

from moth_gold.auth import require_contributor, require_staff
from moth_gold.database import create_database
from moth_gold.errors import (
    ApiError,
    DatabaseConfigurationError,
    DatabaseRequestError,
)
from moth_gold.listings import create_offers, create_requests, get_public_offer, list_offers, list_requests
from moth_gold.policies import current_policy
from moth_gold.messaging import send_message
from moth_gold.listings import _uuid
from moth_gold.listings import renew_offer
from moth_gold.responses import response
from moth_gold.reviews import list_member_reviews, submit_review
from moth_gold.sync import _time, pull as sync_pull, push as sync_push
from moth_gold.table_registry import TABLES
from moth_gold.operations import run
from moth_gold.photos import listing_photo


def _cors_origins():
    configured = os.environ.get(
        "CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
    )
    origins = [origin.strip() for origin in configured.split(",") if origin.strip()]
    for origin in origins:
        parsed = urlparse(origin)
        if (
            "*" in origin
            or parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            raise RuntimeError("CORS_ORIGINS must contain explicit HTTP(S) origins")
        if parsed.path or parsed.query or parsed.fragment:
            raise RuntimeError("CORS_ORIGINS entries must not include paths")
        try:
            parsed.port
        except ValueError as error:
            raise RuntimeError("CORS_ORIGINS contains an invalid port") from error
    return origins


def create_app(database_factory=None):
    application = Flask(__name__)
    application.config["MAX_CONTENT_LENGTH"] = 512 * 1024
    application.extensions["database_factory"] = database_factory or create_database
    CORS(
        application,
        resources={r"/api/*": {"origins": _cors_origins()}},
        allow_headers=["Authorization", "Content-Type"],
        methods=["GET", "POST", "OPTIONS"],
        supports_credentials=False,
    )

    @application.after_request
    def add_api_proxy_key(result):
        if request.headers.get("Authorization") or request.path.startswith(("/api/sync/", "/api/auth/")):
            result.headers["Cache-Control"] = "private, no-store"
        key = os.environ.get("MOTH_GOLD_API_PROXY_KEY") or os.environ.get("CODE_NAME_API_PROXY_KEY")
        if key and getattr(g, "trusted_web_proxy", False):
            result.headers["X-Code-Name-Api-Proxy-Key"] = key
        return result

    @application.errorhandler(ApiError)
    def handle_api_error(error):
        return response(None, error.code, error.message, error.status)

    @application.errorhandler(DatabaseConfigurationError)
    def handle_database_configuration_error(error):
        application.logger.error("Database configuration error: %s", error)
        return response(
            None,
            "CONFIGURATION_ERROR",
            "The service is not configured.",
            503,
        )

    @application.errorhandler(DatabaseRequestError)
    def handle_database_request_error(error):
        application.logger.exception("Database request error")
        return response(
            None,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable.",
            503,
        )

    @application.errorhandler(HTTPException)
    def handle_http_error(error):
        if error.code == 413:
            return response(
                None,
                "PAYLOAD_TOO_LARGE",
                "The request body is too large.",
                413,
            )
        if error.code == 404:
            return response(None, "NOT_FOUND", "The requested route was not found.", 404)
        return response(
            None,
            "INVALID_REQUEST",
            "The request could not be processed.",
            error.code or 400,
        )

    @application.errorhandler(Exception)
    def handle_unexpected_error(error):
        application.logger.exception("Unhandled API exception")
        return response(
            None,
            "INTERNAL_ERROR",
            "An unexpected server error occurred.",
            500,
        )

    def database():
        return application.extensions["database_factory"]()

    def signed_account():
        return require_contributor(database(), request.headers.get("Authorization"))

    @application.get("/api/auth/contributor")
    def contributor_session():
        signed_account()
        return response({"status": "ready"}, "OK", "Contributor session verified.")

    @application.post("/api/conversations/<conversation_uuid>/messages")
    def conversation_message(conversation_uuid):
        db = database()
        actor = require_contributor(db, request.headers.get("Authorization"))
        result = send_message(db, actor["uuid"], conversation_uuid, request.get_json())
        return response(result, "OK", "Message recorded.")

    @application.post("/api/offers/<offer_uuid>/conversation")
    def offer_conversation(offer_uuid):
        db = database()
        actor = require_contributor(db, request.headers.get("Authorization"))
        thread_uuid = db.open_conversation(actor["uuid"], _uuid(offer_uuid, "offer UUID"))
        if thread_uuid is None:
            raise ApiError(403, "FORBIDDEN", "A conversation cannot be opened for this offer.")
        return response({"uuid": thread_uuid}, "OK", "Conversation retrieved.")

    @application.post("/api/messages/<message_uuid>/read")
    def message_read(message_uuid):
        db = database()
        actor = require_contributor(db, request.headers.get("Authorization"))
        read_at = db.mark_message_read(actor["uuid"], _uuid(message_uuid, "message UUID"))
        if read_at is None:
            raise ApiError(403, "FORBIDDEN", "Only the recipient can mark this message as read.")
        return response({"readAt": read_at}, "OK", "Message marked as read.")

    @application.post("/api/conversations/<conversation_uuid>/exchanges")
    def open_exchange(conversation_uuid):
        db = database()
        actor = require_contributor(db, request.headers.get("Authorization"))
        body = request.get_json()
        if not isinstance(body, dict) or body.keys() != {"uuid"}:
            raise ApiError(400, "INVALID_REQUEST", "Provide an exchange UUID.")
        result = db.act_on_exchange(actor["uuid"], _uuid(conversation_uuid, "conversation UUID"),
                                    "open", _uuid(body["uuid"], "exchange UUID"))
        if result is None:
            raise ApiError(403, "FORBIDDEN", "An exchange cannot be opened for this conversation.")
        return response(result, "OK", "Exchange recorded.")

    @application.post("/api/exchanges/<exchange_uuid>/<operation>")
    def update_exchange(exchange_uuid, operation):
        if operation not in {"confirm", "cancel"}:
            raise ApiError(404, "NOT_FOUND", "The requested exchange action was not found.")
        db = database()
        actor = require_contributor(db, request.headers.get("Authorization"))
        result = db.act_on_exchange(actor["uuid"], _uuid(exchange_uuid, "exchange UUID"), operation)
        if result is None:
            raise ApiError(403, "FORBIDDEN", "This exchange action is not available.")
        return response(result, "OK", "Exchange updated.")

    @application.route("/api/actions/<op>/<target>", methods=["GET", "POST"])
    def marketplace_operation(op, target):
        read = request.method in {"GET", "HEAD"}
        body = {} if read or not request.data else request.get_json()
        result = run(database(), request.headers.get("Authorization"), op, target, body, read)
        return response(result, "OK", "Operation completed.")

    @application.get("/api/sync/<table_name>")
    def sync_table_pull(table_name):
        try:
            page = int(request.args.get("page", "1"))
            page_size = int(request.args.get("pageSize", "50"))
        except ValueError as error:
            raise ApiError(400, "INVALID_REQUEST", "page and pageSize must be whole numbers.") from error
        return response(
            sync_pull(
                database(),
                table_name,
                require_contributor(database(), request.headers.get("Authorization"), sync=True),
                request.args.get("since"),
                page,
                page_size,
            ),
            "SYNC_OK",
            "Sync rows retrieved.",
        )

    @application.post("/api/sync/<table_name>")
    def sync_table_push(table_name):
        account = require_contributor(database(), request.headers.get("Authorization"), sync=True)
        result = sync_push(database(), table_name, account, request.get_json())
        return response(
            result,
            "SYNC_PARTIAL" if result["orphans"] or result["conflicts"] else "SYNC_OK",
            "Sync rows processed.",
        )

    @application.get("/api/sync/full")
    def full_sync():
        account = require_staff(
            database(),
            request.headers.get("Authorization"),
            "system_administrator",
        )
        try:
            page = int(request.args.get("page", "1"))
            size = int(request.args.get("pageSize", "50"))
        except ValueError as error:
            raise ApiError(400, "INVALID_REQUEST", "Invalid page.") from error
        offset = (page - 1) * size
        if page < 1 or not 1 <= size <= 100 or offset > 5000:
            raise ApiError(400, "INVALID_REQUEST", "Invalid page.")
        since = request.args.get("since")
        changed = _time(since, "since").isoformat() if since is not None else None
        pages = database().full_sync(account["uuid"], list(TABLES), changed, offset, size)
        if pages is None:
            raise ApiError(403, "FORBIDDEN", "An active system administrator assignment is required.")
        for name, result in pages.items():
            result.update(table=name, page=page, pageSize=size,
                          hasMore=offset + len(result["items"]) < result["total"])
        return response(pages, "SYNC_OK", "Full sync retrieved.")

    @application.before_request
    def cors_preflight():
        if request.method == "OPTIONS" and request.path.startswith("/api/"):
            return response(None, "OK", "CORS preflight.")
        return None

    @application.before_request
    def require_web_proxy():
        if not request.path.startswith("/api/"):
            return None
        expected = os.environ.get("MOTH_GOLD_WEB_PROXY_KEY") or os.environ.get("CODE_NAME_WEB_PROXY_KEY")
        if not expected and not os.environ.get("VERCEL_ENV"):
            return None
        supplied = request.headers.get("X-Code-Name-Web-Proxy-Key", "")
        if not expected or not hmac.compare_digest(supplied, expected):
            return response(None, "FORBIDDEN", "Web proxy access required.", 403)
        g.trusted_web_proxy = True
        return None

    @application.get("/api/health")
    def health():
        database().select("setting", [("select", "uuid"), ("limit", "1")])
        return response({"status": "ok"}, "HEALTHY", "Service is healthy.")

    @application.get("/api/categories")
    def categories():
        items = database().select("category", [
            ("select", "uuid,name,is_active,rank"),
            ("archived_at", "is.null"),
            ("order", "rank.asc,name.asc,uuid.asc"),
        ])
        return response({"items": items}, "OK", "Categories retrieved.")

    @application.get("/api/offers")
    def offers():
        return response(
            list_offers(database(), request.args),
            "OK",
            "Offers retrieved.",
        )

    @application.get("/api/offers/<offer_uuid>")
    def public_offer(offer_uuid):
        return response(get_public_offer(database(), offer_uuid), "OK", "Offer retrieved.")

    @application.get("/api/policies/<policy_type>")
    def public_policy(policy_type):
        return response(current_policy(database(), policy_type), "OK", "Policy retrieved.")

    @application.post("/api/policies/<policy_uuid>/accept")
    def accept_policy(policy_uuid):
        db = database()
        account = require_contributor(db, request.headers.get("Authorization"))
        if not db.accept_policy(account["uuid"], _uuid(policy_uuid, "policy UUID")):
            raise ApiError(403, "FORBIDDEN", "Only current community rules and terms can be accepted.")
        return response({"accepted": True}, "OK", "Policy accepted.")

    @application.get("/api/requests")
    def requests_list():
        db = database()
        require_contributor(db, request.headers.get("Authorization"))
        return response(
            list_requests(db, request.args),
            "OK",
            "Requests retrieved.",
        )

    @application.get("/api/members/<member_uuid>/reviews")
    def member_reviews(member_uuid):
        db = database()
        require_contributor(db, request.headers.get("Authorization"))
        result = list_member_reviews(db, member_uuid, request.args)
        return response(result, "OK", "Reviews retrieved.")

    @application.post("/api/exchanges/<exchange_uuid>/review")
    def exchange_review(exchange_uuid):
        db = database()
        account = require_contributor(db, request.headers.get("Authorization"))
        result = submit_review(db, account["uuid"], exchange_uuid, request.get_json())
        return response(result, "OK", "Review recorded.")

    @application.route("/api/offers/<offer_uuid>/photo", methods=["GET", "POST"])
    def offer_photo(offer_uuid):
        db = database()
        listing = _uuid(offer_uuid, "offer UUID")
        if request.method == "POST":
            account = require_contributor(db, request.headers.get("Authorization"))
            result = listing_photo(db, listing, account, request.get_json())
        else:
            result = listing_photo(db, listing)
        return response(result, "OK", "Listing photo.")

    @application.post("/api/offers/batch")
    def offers_batch():
        db = database()
        account = require_contributor(db, request.headers.get("Authorization"))
        created_count = create_offers(db, account, request.get_json())
        status = 201 if created_count else 200
        code = "CREATED" if created_count else "OK"
        return response(
            {"created": created_count},
            code,
            "Offers processed.",
            status,
        )

    @application.post("/api/offers/<offer_uuid>/renew")
    def offer_renewal(offer_uuid):
        db = database()
        account = require_contributor(db, request.headers.get("Authorization"))
        result = renew_offer(db, account["uuid"], offer_uuid, request.get_json())
        return response(result, "OK", "Offer renewed.")

    @application.post("/api/requests/batch")
    def requests_batch():
        db = database()
        account = require_contributor(db, request.headers.get("Authorization"))
        created_count = create_requests(db, account, request.get_json())
        status = 201 if created_count else 200
        code = "CREATED" if created_count else "OK"
        return response(
            {"created": created_count},
            code,
            "Requests processed.",
            status,
        )

    @application.post("/api/requests/<request_uuid>/replies")
    def link_offer(request_uuid):
        db = database()
        account = require_contributor(db, request.headers.get("Authorization"))
        body = request.get_json()
        if not isinstance(body, dict) or body.keys() != {"offerUuid"}:
            raise ApiError(400, "INVALID_REQUEST", "Provide the UUID of the offer to link.")
        reply_uuid = db.link_offer(
            account["uuid"], _uuid(request_uuid, "request UUID"), _uuid(body["offerUuid"], "offer UUID"),
        )
        if reply_uuid is None:
            raise ApiError(403, "FORBIDDEN", "This offer cannot be linked to that request.")
        return response({"uuid": reply_uuid}, "OK", "Offer linked.")

    return application


app = create_app()

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    app.run(
        host="127.0.0.1",
        port=int(os.environ.get("PORT", "5000")),
        debug=False,
    )
