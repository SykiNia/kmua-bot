"""Message entity helpers (pyrogram -> quote-api payload)."""

from __future__ import annotations

import pyrogram
from pyrogram import enums

_ENTITY_TYPE_NAMES: dict[enums.MessageEntityType, str] = {
    enums.MessageEntityType.MENTION: "mention",
    enums.MessageEntityType.HASHTAG: "hashtag",
    enums.MessageEntityType.CASHTAG: "cashtag",
    enums.MessageEntityType.BOT_COMMAND: "bot_command",
    enums.MessageEntityType.URL: "url",
    enums.MessageEntityType.EMAIL: "email",
    enums.MessageEntityType.PHONE_NUMBER: "phone_number",
    enums.MessageEntityType.BOLD: "bold",
    enums.MessageEntityType.ITALIC: "italic",
    enums.MessageEntityType.UNDERLINE: "underline",
    enums.MessageEntityType.STRIKETHROUGH: "strikethrough",
    enums.MessageEntityType.SPOILER: "spoiler",
    enums.MessageEntityType.CODE: "code",
    enums.MessageEntityType.PRE: "pre",
    enums.MessageEntityType.BLOCKQUOTE: "blockquote",
    enums.MessageEntityType.TEXT_LINK: "text_link",
    enums.MessageEntityType.TEXT_MENTION: "text_mention",
    enums.MessageEntityType.BANK_CARD: "bank_card",
    enums.MessageEntityType.CUSTOM_EMOJI: "custom_emoji",
    enums.MessageEntityType.DATE_TIME: "date_time",
}


def entity_to_dict(entity: pyrogram.types.MessageEntity) -> dict:
    kind = _ENTITY_TYPE_NAMES.get(entity.type, "unknown")
    if kind == "blockquote" and getattr(entity, "expandable", None):
        kind = "expandable_blockquote"
    out: dict = {
        "type": kind,
        "offset": entity.offset,
        "length": entity.length,
    }
    if kind == "text_link" and getattr(entity, "url", None):
        out["url"] = entity.url
    elif kind == "text_mention" and getattr(entity, "user", None) is not None:
        user = entity.user
        out["user"] = {
            "id": user.id,
            "is_bot": bool(getattr(user, "is_bot", False)),
            "first_name": getattr(user, "first_name", "") or "",
        }
    elif kind == "pre" and getattr(entity, "language", None):
        out["language"] = entity.language
    elif kind == "custom_emoji" and getattr(entity, "custom_emoji_id", None):
        out["custom_emoji_id"] = entity.custom_emoji_id
    elif kind == "date_time":
        if getattr(entity, "unix_time", None) is not None:
            out["unix_time"] = entity.unix_time
        if getattr(entity, "date_time_format", None):
            out["date_time_format"] = entity.date_time_format
    return out


def entities_to_list(entities: list | None) -> list[dict] | None:
    if not entities:
        return None
    return [entity_to_dict(entity) for entity in entities]


def quote_selection(quote: object | None) -> dict | None:
    """Normalize pyrogram TextQuote into {text, entities?}."""
    if quote is None:
        return None
    text = getattr(quote, "text", None)
    if text and text.strip():
        out: dict = {"text": text}
        entities = entities_to_list(getattr(quote, "entities", None))
        if entities:
            out["entities"] = entities
        return out
    rich_texts = getattr(quote, "rich_texts", None)
    if isinstance(rich_texts, list) and rich_texts:
        # Fall back to concatenating plain string parts if present.
        parts: list[str] = []
        for part in rich_texts:
            if isinstance(part, str):
                parts.append(part)
        text = "\n".join(p for p in parts if p)
        if text.strip():
            return {"text": text}
    return None
