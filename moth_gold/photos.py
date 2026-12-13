import base64
import binascii
import io
from uuid import uuid4

from PIL import Image

from .errors import ApiError


def listing_photo(database, listing, account=None, body=None):
    if account is None:
        item = database.photo_record(None, listing, None, None)
        if not item:
            raise ApiError(404, "NOT_FOUND", "No active listing photo.")
        content = database.photo_bytes(item["path"])
        return {"uuid": item["uuid"], "jpeg": base64.b64encode(content).decode("ascii")}

    if not database.photo_record(account["uuid"], listing, None, None):
        raise ApiError(403, "FORBIDDEN", "Only the active listing owner can attach a photo.")
    if not isinstance(body, dict) or set(body) != {"jpeg"} or not isinstance(body["jpeg"], str):
        raise ApiError(400, "INVALID_REQUEST", "Provide a base64 JPEG.")
    try:
        raw = base64.b64decode(body["jpeg"], validate=True)
        with Image.open(io.BytesIO(raw), formats=["JPEG"]) as image:
            if image.width * image.height > 8000000:
                raise ValueError()
            # Re-encode without GPS, EXIF or comments.
            buffer = io.BytesIO()
            clean = image.convert("RGB")
            clean.info.clear()
            clean.save(buffer, "JPEG", quality=85)
            content = buffer.getvalue()
            if len(content) > 350000:
                raise ValueError()
    except (OSError, ValueError, binascii.Error, Image.DecompressionBombError) as error:
        raise ApiError(400, "INVALID_REQUEST", "Use a smaller, valid JPEG.") from error
    key = str(uuid4())
    database.photo_bytes(f"{listing}/{key}.jpg", content)
    if not database.photo_record(account["uuid"], listing, key, len(content)):
        raise ApiError(403, "FORBIDDEN", "This listing is no longer available.")
    return {"uuid": key}
