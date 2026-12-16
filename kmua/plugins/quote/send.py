"""Delivery helpers for rendered quote images."""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass

import pyrogram

from kmua.logger import logger

MAX_PHOTO_BYTES = 10 * 1024 * 1024


@dataclass
class SendResult:
    sent: bool = False
    file_id: str | None = None
    file_unique_id: str | None = None


def fits_photo_limits(image: bytes) -> bool:
    """Telegram rejects photos >10MB, >10000px on a side sum, or ratio >20."""
    if len(image) > MAX_PHOTO_BYTES:
        return False
    if len(image) < 24 or image[:8] != b"\x89PNG\r\n\x1a\n":
        return True
    width, height = struct.unpack(">II", image[16:24])
    if width == 0 or height == 0:
        return True
    return width + height <= 10_000 and max(width, height) / min(width, height) <= 20


async def _send_with_reply_fallback(send_call, reply_to_id: int | None):
    if reply_to_id:
        try:
            return await send_call(reply_to_id)
        except Exception as e:
            logger.debug(
                f"quote reply target missing, sending without reply: {e.__class__.__name__}"
            )
    return await send_call(None)


async def send_quote(
    client: pyrogram.Client,
    chat_id: int,
    image: bytes,
    delivery: str,
    reply_to_id: int | None = None,
    reply_markup: pyrogram.types.InlineKeyboardMarkup | None = None,
    message_thread_id: int | None = None,
) -> SendResult:
    """Send the rendered quote as sticker, photo, or document."""

    async def _send(reply_target: int | None):
        kwargs: dict = {}
        if reply_target:
            kwargs["reply_to_message_id"] = reply_target
        if message_thread_id:
            kwargs["message_thread_id"] = message_thread_id
        if reply_markup is not None:
            kwargs["reply_markup"] = reply_markup

        if delivery == "photo":
            if not fits_photo_limits(image):
                bio = io.BytesIO(image)
                bio.name = "quote.png"
                return await client.send_document(
                    chat_id=chat_id, document=bio, file_name="quote.png", **kwargs
                )
            bio = io.BytesIO(image)
            bio.name = "quote.png"
            return await client.send_photo(chat_id=chat_id, photo=bio, **kwargs)
        if delivery == "document":
            bio = io.BytesIO(image)
            bio.name = "quote.png"
            return await client.send_document(
                chat_id=chat_id, document=bio, file_name="quote.png", **kwargs
            )
        bio = io.BytesIO(image)
        bio.name = "quote.webp"
        return await client.send_sticker(chat_id=chat_id, sticker=bio, **kwargs)

    sent = await _send_with_reply_fallback(_send, reply_to_id)
    if sent is None:
        return SendResult(sent=False)
    if delivery == "sticker" and getattr(sent, "sticker", None) is not None:
        sticker = sent.sticker
        return SendResult(
            sent=True,
            file_id=getattr(sticker, "file_id", None),
            file_unique_id=getattr(sticker, "file_unique_id", None),
        )
    return SendResult(sent=True)
