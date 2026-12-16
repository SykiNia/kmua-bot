"""Inline keyboards for quotes (rating + quote app deep link)."""

from __future__ import annotations

import pyrogram


def build_quote_keyboard(
    *,
    rate_enabled: bool = False,
    app_url: str | None = None,
    app_label: str | None = None,
    up: int = 0,
    down: int = 0,
    quote_id: int | None = None,
    use_irate: bool = False,
) -> pyrogram.types.InlineKeyboardMarkup | None:
    buttons: list[pyrogram.types.InlineKeyboardButton] = []
    if rate_enabled:
        up_label = f"👍 {up}" if up else "👍"
        down_label = f"👎 {down}" if down else "👎"
        if use_irate and quote_id is not None:
            buttons.append(
                pyrogram.types.InlineKeyboardButton(
                    up_label, callback_data=f"irate:{quote_id}:👍"
                )
            )
            buttons.append(
                pyrogram.types.InlineKeyboardButton(
                    down_label, callback_data=f"irate:{quote_id}:👎"
                )
            )
        else:
            buttons.append(
                pyrogram.types.InlineKeyboardButton(up_label, callback_data="rate:👍")
            )
            buttons.append(
                pyrogram.types.InlineKeyboardButton(down_label, callback_data="rate:👎")
            )
    if app_url and app_label:
        buttons.append(
            pyrogram.types.InlineKeyboardButton(app_label, url=app_url)
        )
    if not buttons:
        return None
    return pyrogram.types.InlineKeyboardMarkup([buttons])
