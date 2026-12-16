import re

import pyrogram
from pyrogram.client import Client

from kmua import database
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


def _quote_result(quote) -> pyrogram.types.InlineQueryResult | None:
    if not quote.img:
        return None
    markup = quote_utils.build_quote_reply_markup(quote)
    if getattr(quote, "delivery", "photo") == "sticker" or getattr(quote, "file_unique_id", None):
        return pyrogram.types.InlineQueryResultCachedSticker(
            quote.img,
            reply_markup=_rating_markup(quote) or markup,
        )
    return pyrogram.types.InlineQueryResultCachedPhoto(
        quote.img,
        title=quote.text or "",
        reply_markup=markup,
    )


async def _can_see_chat_quotes(client, user_id: int, chat_id: int) -> bool:
    if await database.get_association(user_id, chat_id):
        return True
    if client is None:
        return False
    try:
        member = await client.get_chat_member(chat_id, user_id)
    except Exception:
        return False
    status = getattr(member, "status", None)
    if status in (
        pyrogram.enums.ChatMemberStatus.OWNER,
        pyrogram.enums.ChatMemberStatus.ADMINISTRATOR,
        pyrogram.enums.ChatMemberStatus.MEMBER,
    ):
        return True
    return bool(getattr(member, "is_member", False))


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
            if not await _can_see_chat_quotes(client, user.id, chat_id):
                await query.answer([], cache_time=5, is_personal=True)
                return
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
        if scope in ("top", "find") and chat_id:
            if not await _can_see_chat_quotes(client, user.id, chat_id):
                await query.answer([], cache_time=5, is_personal=True)
                return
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
