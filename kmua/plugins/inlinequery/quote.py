import re

import pyrogram
from pyrogram.client import Client

from kmua import common, database
from kmua.logger import logger
from kmua.plugins.quote import utils as quote_utils


def _rating_markup(quote):
    up, down = 0, 0
    rate_enabled = bool(getattr(quote, "rate_enabled", False))
    if not rate_enabled:
        return None
    return pyrogram.types.InlineKeyboardMarkup(
        [
            [
                pyrogram.types.InlineKeyboardButton("👍", callback_data=f"irate:{quote.global_id}:👍"),
                pyrogram.types.InlineKeyboardButton("👎", callback_data=f"irate:{quote.global_id}:👎"),
            ]
        ]
    )


class QuoteStickerResult(pyrogram.types.InlineQueryResultCachedSticker):
    """Cached sticker result that also shows a visible title (global_id)."""

    def __init__(self, sticker_file_id, title: str, description: str = "", **kwargs):
        super().__init__(sticker_file_id, **kwargs)
        self.title = title
        self.description = description

    async def write(self, client):
        result = await super().write(client)
        result.title = self.title
        if self.description:
            result.description = self.description
        return result


def _with_id_button(markup, quote):
    if getattr(quote, "global_id", None) is None:
        return markup
    if not quote.link or not common.is_valid_telegram_url(quote.link):
        return markup
    rows = list(markup.inline_keyboard) if markup is not None else []
    rows.append(
        [
            pyrogram.types.InlineKeyboardButton(
                f"#{quote.global_id}", url=quote.link
            )
        ]
    )
    return pyrogram.types.InlineKeyboardMarkup(rows)


def _quote_result(quote) -> pyrogram.types.InlineQueryResult | None:
    if not quote.img:
        return None
    markup = _with_id_button(
        _rating_markup(quote) or quote_utils.build_quote_reply_markup(quote),
        quote,
    )
    global_id = getattr(quote, "global_id", None)
    title = f"#{global_id}" if global_id is not None else (quote.text or "")
    description = (quote.text or "")[:100]
    if getattr(quote, "delivery", "photo") == "sticker" or getattr(quote, "file_unique_id", None):
        return QuoteStickerResult(
            quote.img,
            title=title,
            description=description,
            reply_markup=markup,
        )
    return pyrogram.types.InlineQueryResultCachedPhoto(
        quote.img,
        title=title,
        description=description,
        reply_markup=markup,
    )


async def query_quote(
    client: Client,
    query: pyrogram.types.InlineQuery,
    chat_id: int | None = None,
    text: str = "",
):
    try:
        user = query.from_user
        results: list[pyrogram.types.InlineQueryResult] = []
        if chat_id is not None:
            quotes = await database.get_chat_quotes(
                chat_id=chat_id,
                query=text,
                limit=50,
            )
        else:
            quotes = await database.take_quotes_user_can_see(user.id, text, 50)
        for quote in quotes:
            markup = quote_utils.build_quote_reply_markup(quote)
            result = _quote_result(quote)
            if result is not None:
                results.append(result)
            if quote_utils.has_visible_text(quote.text):
                author_name = quote_utils.format_quote_button_text(
                    quote.user, quote.user_id
                )
                results.append(
                    pyrogram.types.InlineQueryResultArticle(
                        title=(quote.text or "").strip(),
                        input_message_content=pyrogram.types.InputTextMessageContent(
                            message_text=quote.text or "",
                        ),
                        description=author_name,
                        reply_markup=markup,
                    )
                )
            if len(results) >= 50:
                break
        await query.answer(results[:49], cache_time=5, is_personal=True)
    except Exception as e:
        logger.error(f"Error querying quote: {e}")


async def query_quote_group(
    client: Client,
    query: pyrogram.types.InlineQuery,
    chat_id: int,
    scope: str,
    text: str,
    offset: int = 0,
):
    """quote-bot inline scopes: `top:<chat>`, `find:<chat>` and liked quotes."""
    try:
        user = query.from_user
        limit = 50
        page = offset // limit + 1
        if scope == "top":
            result = await database.get_chat_top_quotes_paged(
                chat_id, page=page, size=limit, query=text
            )
        elif scope == "find":
            result = await database.get_chat_all_quotes_paged(
                chat_id, page=page, size=limit, query=text
            )
        else:
            result = await database.get_user_liked_quotes_paged(
                user.id, page=page, size=limit, query=text
            )
        results: list[pyrogram.types.InlineQueryResult] = []
        for quote in result.items:
            item = _quote_result(quote)
            if item is not None:
                results.append(item)
        next_offset = str(offset + limit) if len(result.items) >= limit else ""
        await query.answer(
            results[:50],
            cache_time=300 if scope == "top" and not text else 5,
            is_personal=True,
            next_offset=next_offset,
        )
    except Exception as e:
        logger.error(f"Error querying quote group: {e}")
