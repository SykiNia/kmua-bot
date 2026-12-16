"""Sender resolution helpers ported from quote-bot's sender modules."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

import pyrogram
from pyrogram import enums

_SYNTHETIC_BASE = 2_100_000_000_000


def hash_code(value: str) -> int:
    h = 0
    for ch in value:
        h = ((h << 5) - h + ord(ch)) & 0xFFFFFFFF
        if h >= 0x80000000:
            h -= 0x100000000
    return h


def synthetic_id(name: str) -> int:
    return -(_SYNTHETIC_BASE + abs(hash_code(name)))


def is_synthetic_id(value: int | None) -> bool:
    return isinstance(value, int) and value <= -_SYNTHETIC_BASE


@dataclass
class Sender:
    id: int | None = None
    name: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    username: str | None = None
    title: str | None = None
    author_signature: str | None = None
    emoji_status: str | None = None
    photo: dict | None | bool = None
    accent_color_id: int | None = None
    background_emoji_id: str | None = None
    synthetic: bool = False

    def copy(self) -> "Sender":
        return Sender(**self.__dict__)


def compose_name(sender: Sender) -> str | None:
    name = sender.name
    if sender.title:
        name = sender.title
    if sender.first_name:
        name = sender.first_name
    if sender.last_name:
        name = f"{name} {sender.last_name}" if name else sender.last_name
    return name


def stub_from_name(name: str) -> Sender:
    return Sender(id=synthetic_id(name), name=name, synthetic=True)


def sender_from_user(user: pyrogram.types.User | None) -> Sender | None:
    if user is None:
        return None
    first_name = user.first_name or None
    last_name = user.last_name or None
    full_name = " ".join(x for x in (first_name, last_name) if x) or user.username or ""
    emoji_status = None
    if getattr(user, "emoji_status", None) is not None:
        emoji_status = getattr(user.emoji_status, "custom_emoji_id", None) or getattr(
            user.emoji_status, "emoji", None
        )
    return Sender(
        id=user.id,
        name=full_name,
        first_name=first_name,
        last_name=last_name,
        username=user.username,
        emoji_status=emoji_status,
        accent_color_id=getattr(user, "accent_color_id", None),
        background_emoji_id=getattr(user, "background_custom_emoji_id", None),
    )


def sender_from_chat(chat: pyrogram.types.Chat | Any) -> Sender | None:
    if chat is None:
        return None
    title = getattr(chat, "title", None)
    first_name = getattr(chat, "first_name", None)
    last_name = getattr(chat, "last_name", None)
    if title is None and (first_name or last_name):
        title = " ".join(x for x in (first_name, last_name) if x)
    return Sender(
        id=getattr(chat, "id", None),
        name=title,
        title=title,
        first_name=first_name,
        last_name=last_name,
        username=getattr(chat, "username", None),
        accent_color_id=getattr(chat, "accent_color_id", None),
        background_emoji_id=getattr(chat, "background_custom_emoji_id", None),
    )


def _origin_sender(origin: Any) -> Sender | None:
    if origin is None:
        return None
    origin_type = getattr(origin, "type", None)
    if origin_type == enums.MessageOriginType.USER:
        return sender_from_user(getattr(origin, "sender_user", None))
    if origin_type == enums.MessageOriginType.HIDDEN_USER:
        name = getattr(origin, "sender_user_name", "") or ""
        return Sender(id=synthetic_id(name), name=name, synthetic=True)
    if origin_type == enums.MessageOriginType.CHAT:
        sender = sender_from_chat(getattr(origin, "sender_chat", None))
        if sender and getattr(origin, "author_signature", None):
            sender.author_signature = origin.author_signature
        return sender
    if origin_type == enums.MessageOriginType.CHANNEL:
        sender = sender_from_chat(getattr(origin, "chat", None))
        if sender and getattr(origin, "author_signature", None):
            sender.author_signature = origin.author_signature
        return sender
    return None


def resolve_message_origin(origin: Any) -> Sender | None:
    return _origin_sender(origin)


def message_origin_dict(origin: Any) -> dict | None:
    """Convert pyrogram MessageOrigin to the simple dict used by the assembler."""
    if origin is None:
        return None
    origin_type = getattr(origin, "type", None)
    if origin_type == enums.MessageOriginType.USER:
        user = sender_from_user(getattr(origin, "sender_user", None))
        return {"type": "user", "sender_user": sender_to_dict(user)}
    if origin_type == enums.MessageOriginType.HIDDEN_USER:
        return {
            "type": "hidden_user",
            "sender_user_name": getattr(origin, "sender_user_name", "") or "",
        }
    if origin_type == enums.MessageOriginType.CHAT:
        sender = sender_from_chat(getattr(origin, "sender_chat", None))
        return {
            "type": "chat",
            "sender_chat": sender_to_dict(sender),
            "author_signature": getattr(origin, "author_signature", None),
        }
    if origin_type == enums.MessageOriginType.CHANNEL:
        sender = sender_from_chat(getattr(origin, "chat", None))
        return {
            "type": "channel",
            "chat": sender_to_dict(sender),
            "author_signature": getattr(origin, "author_signature", None),
        }
    return None


def sender_to_dict(sender: Sender | None) -> dict | None:
    if sender is None:
        return None
    return {
        "id": sender.id,
        "name": sender.name,
        "first_name": sender.first_name,
        "last_name": sender.last_name,
        "username": sender.username,
        "title": sender.title,
        "author_signature": sender.author_signature,
        "emoji_status": sender.emoji_status,
        "photo": sender.photo,
        "accentColorId": sender.accent_color_id,
        "backgroundEmojiId": sender.background_emoji_id,
        "synthetic": sender.synthetic,
    }


# ---- cached profile lookups -------------------------------------------------

_photo_cache: dict[int, tuple[float, dict | None]] = {}
_colors_cache: dict[int, tuple[float, dict | None]] = {}
_PHOTO_TTL = 300.0
_COLORS_TTL = 1800.0


def _pick_thumbnail(media: Any) -> dict | None:
    thumbs = getattr(media, "thumbs", None) or []
    best = None
    best_area = -1
    for thumb in thumbs:
        area = (getattr(thumb, "width", 0) or 0) * (getattr(thumb, "height", 0) or 0)
        if area >= best_area:
            best_area = area
            best = thumb
    if best is not None and getattr(best, "file_id", None):
        return {
            "file_id": best.file_id,
            "width": getattr(best, "width", None),
            "height": getattr(best, "height", None),
        }
    return None


async def resolve_sender_photo(client: pyrogram.Client, sender_id: int) -> dict | None:
    if not sender_id or is_synthetic_id(sender_id):
        return None
    now = time.monotonic()
    cached = _photo_cache.get(sender_id)
    if cached and now - cached[0] < _PHOTO_TTL:
        return cached[1]
    try:
        chat = await asyncio.wait_for(client.get_chat(sender_id), timeout=3.0)
        photo = getattr(chat, "photo", None) if chat is not None else None
        result = None
        if photo is not None:
            file_id = getattr(photo, "big_file_id", None) or getattr(
                photo, "file_id", None
            )
            if file_id:
                result = {
                    "big_file_id": file_id,
                    "big_file_unique_id": getattr(photo, "big_file_unique_id", None)
                    or getattr(photo, "file_unique_id", None),
                }
    except Exception:
        return None
    if len(_photo_cache) > 5000:
        _photo_cache.clear()
    _photo_cache[sender_id] = (now, result)
    return result


async def resolve_sender_colors(client: pyrogram.Client, sender_id: int) -> dict | None:
    if not sender_id or is_synthetic_id(sender_id):
        return None
    now = time.monotonic()
    cached = _colors_cache.get(sender_id)
    if cached and now - cached[0] < _COLORS_TTL:
        return cached[1]
    try:
        chat = await asyncio.wait_for(client.get_chat(sender_id), timeout=3.0)
    except Exception:
        return None
    if chat is None:
        return None
    out: dict = {}
    accent = getattr(chat, "accent_color_id", None)
    emoji = getattr(chat, "background_custom_emoji_id", None)
    if accent is not None:
        out["accentColorId"] = accent
    if emoji:
        out["backgroundEmojiId"] = emoji
    result = out or None
    if len(_colors_cache) > 5000:
        _colors_cache.clear()
    _colors_cache[sender_id] = (now, result)
    return result
