from .errors import ApiError
from .listings import _text, _uuid


def send_message(database, actor_uuid, conversation_uuid, payload):
    if not isinstance(payload, dict) or payload.keys() != {"uuid", "body"}:
        raise ApiError(400, "INVALID_REQUEST", "Provide a message UUID and text.")
    message_uuid = _uuid(payload["uuid"], "message UUID")
    conversation_uuid = _uuid(conversation_uuid, "conversation UUID")
    body = _text(payload["body"], "body", 5000)
    stored_uuid = database.send_message(actor_uuid, conversation_uuid, message_uuid, body)
    if stored_uuid is None:
        raise ApiError(403, "FORBIDDEN", "This message cannot be sent to that conversation.")
    return {"uuid": stored_uuid}
