import unicodedata
from typing import Any

import pyrogram

from kmua import common

_INVISIBLE_CHARS = frozenset(
    "\u034f\u115f\u1160\u17b4\u17b5\u180e\u2800\u3164\uffa0"
)


def _is_invisible_char(ch: str) -> bool:
    return (
        ch.isspace()
        or ch in _INVISIBLE_CHARS
        or unicodedata.category(ch) in {"Cc", "Cf", "Cs", "Zl", "Zp", "Zs"}
    )


def _sanitize_button_text(text: str | None) -> str:
    if not text:
        return ""
    cleaned = "".join(" " if unicodedata.category(ch) == "Cc" else ch for ch in text)
    start = 0
    end = len(cleaned)
    while start < end and _is_invisible_char(cleaned[start]):
        start += 1
    while end > start and _is_invisible_char(cleaned[end - 1]):
        end -= 1
    cleaned = cleaned[start:end]
    if not any(not _is_invisible_char(ch) for ch in cleaned):
        return ""
    return cleaned


def has_visible_text(text: str | None) -> bool:
    return bool(_sanitize_button_text(text))


def format_quote_button_text(user: Any, user_id: int) -> str:
    raw_name = getattr(user, "full_name", None) if user is not None else None
    name = _sanitize_button_text(raw_name)
    if not name:
        return str(user_id)
    if len(name) > 16:
        return name[:16].rstrip() + "..."
    return name


def build_quote_reply_markup(
    quote: Any,
    button_text: str | None = None,
) -> pyrogram.types.InlineKeyboardMarkup | None:
    link = getattr(quote, "link", None)
    if not common.is_valid_telegram_url(link):
        return None
    if button_text is not None:
        label = _sanitize_button_text(button_text) or "↗️"
    else:
        label = format_quote_button_text(
            getattr(quote, "user", None),
            getattr(quote, "user_id", 0),
        )
    return pyrogram.types.InlineKeyboardMarkup(
        [[pyrogram.types.InlineKeyboardButton(text=label, url=link)]]
    )
