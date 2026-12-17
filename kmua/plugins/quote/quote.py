import asyncio
import html
import math
import random
import re
from dataclasses import dataclass, replace

import pyrogram
from pyrogram import enums, filters
from pyrogram.client import Client as PyrogramClient
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from kmua import common, database, i18n
from kmua.common.utils import GROUP_CHAT_TYPES, is_explicit_reply
from kmua.config import app_config
from kmua.logger import logger

from . import stickers, utils
from .assemble import AssembleDeps, assemble_quote_messages
from .color import DEFAULT_BACKGROUND, build_background_color, parse_color
from .markup import build_quote_keyboard
from .parse_args import ParsedQuoteArgs, parse_quote_args
from .quote_api import (
    QuoteApiError,
    QuoteApiUnavailableError,
    generate_quote,
)
from .rate_limit import check_quote_rate
from .render import (
    DEFAULT_STICKER_EMOJI,
    QUOTE_BACKDROPS,
    QUOTE_FORMATS,
    QUOTE_STYLES,
    resolve_background_color,
    resolve_delivery,
    resolve_emoji_brand,
    resolve_render_spec,
    resolve_sticker_emojis,
)
from .select import select_source_messages
from .send import send_quote

EMOJI_BRANDS = ("apple", "google", "twitter", "joypixels", "blob")
PARTIAL_MODES = ("framed", "plain", "off")
GAB_PRESETS = (0, 200, 800, 2000)
COLOR_PRESETS = (
    ("🟣", DEFAULT_BACKGROUND),
    ("🔵", "//#17212b"),
    ("🩵", "//#13303a"),
    ("🟢", "//#15321f"),
    ("🟡", "//#3a3110"),
    ("🟠", "//#3d2410"),
    ("🔴", "//#3d1620"),
    ("🩷", "//#3a1528"),
    ("⚪", "transparent"),
    ("🎲", "random"),
)


def _tr(lang: str, key: str, **kwargs) -> str:
    value = i18n.t(key, locale=lang)
    if kwargs:
        try:
            return value.format(**kwargs)
        except Exception:
            return value
    return value


def _html_to_entities(text: str) -> tuple[str, list]:
    """把帮助文本里的 <b>/<code> 转成 Telegram entities，避免 HTML 解析失败。"""
    plain_parts: list[str] = []
    entities: list = []
    stack: list[tuple[str, int]] = []
    offset = 0
    last = 0
    tag_re = re.compile(r"</?(b|code|i|u|s)>")
    for match in tag_re.finditer(text):
        chunk = html.unescape(text[last : match.start()])
        plain_parts.append(chunk)
        offset += len(chunk.encode("utf-16-le")) // 2
        tag = match.group(0)
        if tag.startswith("</"):
            if stack:
                name, start = stack.pop()
                length = offset - start
                if length > 0:
                    if name == "b":
                        entity_type = enums.MessageEntityType.BOLD
                    elif name == "code":
                        entity_type = enums.MessageEntityType.CODE
                    elif name == "i":
                        entity_type = enums.MessageEntityType.ITALIC
                    elif name == "u":
                        entity_type = enums.MessageEntityType.UNDERLINE
                    else:
                        entity_type = enums.MessageEntityType.STRIKETHROUGH
                    entities.append(
                        pyrogram.types.MessageEntity(
                            type=entity_type, offset=start, length=length
                        )
                    )
        else:
            stack.append((match.group(1), offset))
        last = match.end()
    tail = html.unescape(text[last:])
    plain_parts.append(tail)
    entities.sort(key=lambda e: (e.offset, -e.length))
    return "".join(plain_parts), entities


def _pick_setting(*values):
    for value in values:
        if value:
            return value
    return None


def _pick_bool(default: bool, *values) -> bool:
    for value in values:
        if isinstance(value, bool):
            return value
    return default


async def _reply_to(
    client: PyrogramClient,
    chat_id: int,
    text: str,
    reply_to_id: int | None = None,
    parse_mode=None,
    reply_markup=None,
    entities=None,
    disable_preview: bool = False,
):
    kwargs = {}
    if reply_to_id:
        kwargs["reply_to_message_id"] = reply_to_id
    if parse_mode:
        kwargs["parse_mode"] = parse_mode
    if entities:
        kwargs["entities"] = entities
    if reply_markup:
        kwargs["reply_markup"] = reply_markup
    if disable_preview:
        kwargs["link_preview_options"] = pyrogram.types.LinkPreviewOptions(
            is_disabled=True
        )
    try:
        return await client.send_message(chat_id, text, **kwargs)
    except Exception as e:
        logger.warning(
            f"quote reply failed: {e.__class__.__name__}: {e}"
        )
        try:
            kwargs.pop("reply_to_message_id", None)
            return await client.send_message(chat_id, text, **kwargs)
        except Exception as e2:
            logger.warning(
                f"quote reply fallback failed: {e2.__class__.__name__}: {e2}"
            )
            return None


async def _handle_quote_error(
    client: PyrogramClient,
    message: pyrogram.types.Message,
    err: Exception,
    lang: str,
    reply_to_id: int | None = None,
):
    if isinstance(err, QuoteApiError):
        msg = err.message.lower()
        if err.status == 429:
            await _reply_to(
                client,
                message.chat.id,
                _tr(lang, "bot.msg.quote.errors_rate_limit", seconds=30),
                reply_to_id,
            )
        elif "file too large" in msg:
            await _reply_to(client, message.chat.id, _tr(lang, "bot.msg.quote.errors_file_too_large"), reply_to_id)
        elif "unsupported format" in msg:
            await _reply_to(client, message.chat.id, _tr(lang, "bot.msg.quote.errors_invalid_format"), reply_to_id)
        else:
            await _reply_to(client, message.chat.id, _tr(lang, "bot.msg.quote.api_error"), reply_to_id)
        return
    if isinstance(err, QuoteApiUnavailableError):
        await _reply_to(client, message.chat.id, _tr(lang, "bot.msg.quote.errors_api_down"), reply_to_id)
        return
    text = str(err).lower()
    if "not enough rights to send documents" in text:
        key = "errors_no_rights_send_documents"
    elif "not enough rights to send stickers" in text:
        key = "errors_no_rights_send_stickers"
    elif "not enough rights to send photos" in text:
        key = "errors_no_rights_send_photos"
    elif "chat write forbidden" in text or "forbidden" in text:
        key = "errors_chat_write_forbidden"
    elif "bot was blocked" in text:
        key = "errors_bot_blocked"
    elif "user is deactivated" in text:
        key = "errors_user_deactivated"
    elif "stickerset_invalid" in text:
        key = "errors_sticker_set_invalid"
    elif "sticker set full" in text or "too many stickers" in text:
        key = "errors_sticker_set_full"
    elif "request entity too large" in text or "file too big" in text:
        key = "errors_file_too_large"
    elif "message is too long" in text:
        key = "errors_message_too_long"
    elif "timeout" in text or "timed out" in text:
        key = "errors_timeout_error"
    elif "connection" in text or "network" in text:
        key = "errors_network_error"
    else:
        key = "errors_telegram_error"
    await _reply_to(client, message.chat.id, _tr(lang, f"bot.msg.quote.{key}"), reply_to_id)


async def _save_quote_settings(
    chat, user, group: bool, field: str, value, section: str = "quote"
):
    if group:
        config = await database.get_chat_config(chat)
        if section == "quote":
            setattr(config.quote, field, value)
        else:
            setattr(config, field, value)
        await database.update_chat_config(chat, config)
    else:
        config = await database.get_user_config(user)
        if section == "quote":
            setattr(config.quote, field, value)
        else:
            setattr(config, field, value)
        await database.update_user_config(user.id, config)


def _is_group(chat) -> bool:
    return chat is not None and chat.type in GROUP_CHAT_TYPES


def _lang_of(chat_config, user_config) -> str:
    return chat_config.lang or user_config.lang or "zh-CN"


async def _require_admin(message: pyrogram.types.Message, lang: str) -> bool:
    user = message.sender_chat or message.from_user
    chat = message.chat
    if user is None or chat is None:
        return False
    if not _is_group(chat):
        return True
    if not await common.can_user_manage_bot_in_chat(user, chat):
        await message.reply_text(_tr(lang, "bot.msg.no_permission_group"))
        return False
    return True


def _default_show_reply(chat_config, user_config) -> bool:
    return _pick_bool(
        False,
        chat_config.quote.show_reply,
        user_config.quote.show_reply,
    )


async def _render_quote(
    client: PyrogramClient,
    message: pyrogram.types.Message,
    sources: list[pyrogram.types.Message],
    flag: ParsedQuoteArgs,
    chat_config,
    user_config,
    lang: str,
    user,
    db_chat,
    db_user,
    is_private: bool,
    send_created_text: bool,
):
    chat = message.chat
    group = _is_group(chat)
    q_setting = chat_config.quote
    u_setting = user_config.quote

    bg_setting = _pick_setting(q_setting.background_color, u_setting.background_color)
    emoji_suffix = _pick_setting(q_setting.emoji_suffix, u_setting.emoji_suffix)
    emoji_brand_setting = _pick_setting(q_setting.emoji_brand, u_setting.emoji_brand)
    style = _pick_setting(q_setting.style, u_setting.style)
    backdrop = _pick_setting(q_setting.backdrop, u_setting.backdrop)
    default_format = (
        q_setting.format if group else _pick_setting(q_setting.format, u_setting.format)
    )
    has_format_flag = flag.png or flag.img or flag.stories
    spec_flag = flag
    if not has_format_flag and default_format:
        spec_flag = replace(
            flag,
            img=default_format == "image",
            png=default_format == "png",
        )
    spec = resolve_render_spec(spec_flag)
    background_color = resolve_background_color(flag.color, bg_setting)
    emoji_brand = resolve_emoji_brand(emoji_brand_setting)
    emojis = resolve_sticker_emojis(emoji_suffix)

    hidden = bool(
        flag.hidden or chat_config.hidden or user_config.hidden
    )
    group_privacy = bool(chat_config.privacy) if group else False
    default_media = _pick_bool(
        False, q_setting.media if group else u_setting.media
    )
    default_reply = _default_show_reply(chat_config, user_config)
    default_crop = _pick_bool(False, q_setting.crop if group else u_setting.crop)
    quote_mode = _pick_setting(
        q_setting.partial_mode if group else u_setting.partial_mode, "framed"
    ) or "framed"
    show_sender_tag = _pick_bool(
        True,
        q_setting.sender_tag if group else u_setting.sender_tag,
    )
    show_topic = _pick_bool(
        False,
        q_setting.show_topic if group else u_setting.show_topic,
    )

    if send_created_text:
        try:
            await message.reply_text(
                i18n.trl("bot.msg.quote.created", locale=lang),
                parse_mode=enums.ParseMode.HTML,
            )
        except Exception:
            pass

    deps = AssembleDeps(
        client=client,
        chat_id=chat.id,
        chat_type="private" if is_private else "group",
        lang=lang,
        hidden=hidden,
        crop=flag.crop or default_crop,
        force_media=flag.media or default_media,
        text_only=flag.text,
        show_reply=flag.reply or default_reply,
        quote_mode=quote_mode,
        show_sender_tag=show_sender_tag,
        show_topic=show_topic,
        group_privacy=group_privacy,
        is_group=group,
    )
    assembled = await assemble_quote_messages(sources, deps)
    if not assembled.messages:
        await _reply_to(
            client, chat.id, _tr(lang, "bot.msg.quote.empty_forward"), message.id
        )
        return

    first_source = sources[0]
    quote_link = common.get_msg_link(first_source)
    if not quote_link:
        quote_link = f"https://t.me/c/{str(chat.id).removeprefix('-100')}/{first_source.id}"

    local_id = None
    if group and spec.delivery == "sticker":
        try:
            existing_quote = await database.get_quote_by_link(quote_link)
            if existing_quote is not None and existing_quote.local_id is not None:
                local_id = existing_quote.local_id
            else:
                local_id = await database.get_next_quote_local_id(chat.id)
        except Exception:
            local_id = None

    request_payload = {
        "type": spec.type,
        "format": spec.format,
        "backgroundColor": background_color,
        "width": spec.width,
        "height": spec.height,
        "scale": spec.scale,
        "emojiBrand": emoji_brand,
        "messages": assembled.messages,
    }
    if style:
        request_payload["style"] = style
    if backdrop:
        request_payload["backdrop"] = backdrop

    try:
        rendered = await generate_quote(request_payload)
    except Exception as e:
        logger.warning(f"quote generation failed: {e.__class__.__name__}: {e}")
        await _handle_quote_error(client, message, e, lang, message.id)
        return

    delivery = resolve_delivery(spec.delivery, spec.type, rendered.quote_type)
    is_sticker = delivery == "sticker"

    rate_enabled = bool(
        group and is_sticker and (chat_config.rate or flag.rate)
    )
    reply_markup = build_quote_keyboard(rate_enabled=rate_enabled)

    try:
        sent = await send_quote(
            client,
            chat.id,
            rendered.image,
            delivery,
            reply_to_id=message.id,
            reply_markup=reply_markup,
            message_thread_id=getattr(message, "message_thread_id", None)
            if getattr(message, "topic_message", False)
            else None,
        )
    except Exception as e:
        logger.warning(f"quote send failed: {e.__class__.__name__}: {e}")
        await _handle_quote_error(client, message, e, lang, message.id)
        return

    if not sent.sent:
        return

    if is_sticker and sent.file_id and sent.file_unique_id and rendered.quote_type == "quote":
        first = sources[0]
        link = quote_link
        quote_text_parts = []
        for source in sources:
            value = getattr(source, "text", None) or getattr(source, "caption", None)
            if value:
                quote_text_parts.append(str(value))
        quote_text = "\n".join(quote_text_parts)[:4096] if quote_text_parts else None
        authors = None
        if not assembled.privacy:
            seen: set[str] = set()
            authors = []
            for item in assembled.messages:
                sender = item.get("from") or {}
                sender_id = sender.get("id")
                name = sender.get("name")
                if not isinstance(name, str) or name == "false":
                    first_name = sender.get("first_name") or ""
                    last_name = sender.get("last_name") or ""
                    name = " ".join(x for x in (first_name, last_name) if x) or None
                if not name:
                    continue
                key = f"id:{sender_id}" if sender_id is not None else f"name:{name}"
                if key in seen:
                    continue
                seen.add(key)
                authors.append(
                    {
                        "telegram_id": sender_id,
                        "first_name": sender.get("first_name"),
                        "last_name": sender.get("last_name"),
                        "username": sender.get("username"),
                        "name": name,
                    }
                )
        source_info = {
            "chat_id": chat.id,
            "message_ids": [getattr(s, "id", None) for s in sources if getattr(s, "id", None)],
            "date": None,
        }
        date = getattr(first, "date", None)
        if date is not None:
            source_info["date"] = date.isoformat() if hasattr(date, "isoformat") else str(date)
        has_media = any(
            bool(
                item.get("media")
                or item.get("album")
                or item.get("document")
                or item.get("audio")
                or item.get("mediaType") in ("story", "paid_preview")
            )
            for item in assembled.messages
        )
        has_voice = any(
            bool(item.get("voice") or (item.get("replyMessage") or {}).get("media", {}).get("kind") == "voice")
            for item in assembled.messages
        )
        quote_origin = common.get_message_origin(first)
        db_quote_user = db_user
        if quote_origin is not None:
            try:
                db_quote_user = await database.upsert_user(quote_origin) or db_user
            except Exception:
                db_quote_user = db_user
        payload = {
            "version": 1,
            "messages": assembled.messages,
            "backgroundColor": background_color,
            "emojiBrand": emoji_brand,
            "style": style,
            "backdrop": backdrop,
            "scale": spec.scale,
            "width": spec.width,
            "height": spec.height,
            "type": spec.type,
            "format": spec.format,
        }
        try:
            await database.add_quote(
                chat=db_chat,
                user=db_quote_user,
                qer=db_user,
                link=link,
                message_id=first.id,
                text=quote_text,
                img=sent.file_id,
                file_unique_id=sent.file_unique_id,
                delivery="sticker",
                payload=payload,
                authors=authors,
                message_count=len(assembled.messages),
                has_voice=has_voice,
                has_media=has_media,
                source=source_info,
                rate_enabled=rate_enabled,
            )
        except Exception as e:
            logger.warning(f"quote persist failed: {e.__class__.__name__}: {e}")
        if common.random_chance(app_config.coin_add_chance_for_user_make_quote):
            try:
                await database.add_user_coins(db_user.id, 16 * random.randint(1, 9))
            except Exception:
                pass
        if common.random_chance(app_config.coin_add_chance_for_quote_user):
            try:
                await database.add_user_coins(
                    db_quote_user.id, 16 * random.randint(1, 9)
                )
            except Exception:
                pass


async def _handle_q_command(
    client: PyrogramClient,
    message: pyrogram.types.Message,
    arg_string: str,
    mention_form: bool = False,
):
    user = message.sender_chat or message.from_user
    chat = message.chat
    if not chat or not chat.id or not user:
        return
    is_private = chat.type == pyrogram.enums.ChatType.PRIVATE
    if not is_private and not _is_group(chat):
        return
    try:
        db_user = await database.upsert_user(user)
        db_chat = await database.upsert_chat(chat)
    except Exception as e:
        logger.warning(f"quote upsert failed: {e.__class__.__name__}: {e}")
        return
    if not db_user or not db_chat:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    flag = parse_quote_args(arg_string)
    if mention_form and flag.unknown:
        return

    if not _is_group(chat) and not is_private:
        return

    if not mention_form:
        reply = message.reply_to_message
        if (
            reply is None
            or (reply is not None and getattr(reply, "forum_topic_created", None) is not None)
            or not is_explicit_reply(message)
        ):
            if is_private:
                return
            await message.reply_text(
                _tr(lang, "bot.msg.quote.reply_to_required"),
                parse_mode=enums.ParseMode.HTML,
            )
            return

    if not _check_rate_sync(client, message, chat.id, user.id, lang):
        return

    default_reply = _default_show_reply(chat_config, user_config)
    sources = await select_source_messages(
        client,
        message,
        chat.id,
        is_private,
        flag.count,
        flag.reply or default_reply,
    )
    if not sources:
        await _reply_to(
            client, chat.id, _tr(lang, "bot.msg.quote.empty_forward"), message.id
        )
        return

    await _render_quote(
        client,
        message,
        sources,
        flag,
        chat_config,
        user_config,
        lang,
        user,
        db_chat,
        db_user,
        is_private,
        send_created_text=not mention_form,
    )


def _check_rate_sync(
    client: PyrogramClient,
    message: pyrogram.types.Message,
    chat_id: int,
    user_id: int | None,
    lang: str,
) -> bool:
    decision = check_quote_rate(user_id, chat_id)
    if decision.ok:
        return True
    if decision.notify:
        common.spawn(
            _reply_to(
                client,
                chat_id,
                _tr(lang, "bot.msg.quote.rate_limit", seconds=decision.retry_after_seconds),
                getattr(message, "id", None),
            ),
            name="quote-rate-limit-notice",
        )
    return False


@PyrogramClient.on_message(filters.command("q") & filters.group, group=0)
async def make_quote(client: PyrogramClient, message: pyrogram.types.Message):
    arg_string = " ".join(message.command[1:]) if message.command else ""
    await _handle_q_command(client, message, arg_string)


@PyrogramClient.on_message(filters.command("q") & filters.private, group=0)
async def make_quote_private(client: PyrogramClient, message: pyrogram.types.Message):
    arg_string = " ".join(message.command[1:]) if message.command else ""
    await _handle_q_command(client, message, arg_string)


@PyrogramClient.on_message(filters.group & filters.text, group=1)
async def mention_quote(client: PyrogramClient, message: pyrogram.types.Message):
    if client.me is None or not client.me.username:
        return
    text = str(message.text or "")
    username = client.me.username
    entities = message.entities or []
    mentioned = False
    for entity in entities:
        if getattr(entity, "type", None) == enums.MessageEntityType.MENTION:
            value = text[entity.offset + 1 : entity.offset + entity.length]
            if value.lower() == username.lower():
                mentioned = True
                break
    if not mentioned:
        return
    rest = re.sub(rf"@{re.escape(username)}\b", " ", text, flags=re.IGNORECASE).strip()
    if rest:
        parsed = parse_quote_args(rest)
        if parsed.unknown:
            return
    reply = message.reply_to_message
    if reply is None:
        return
    if client.me is not None and reply.from_user is not None and reply.from_user.id == client.me.id:
        return
    await _handle_q_command(client, message, rest, mention_form=True)


@PyrogramClient.on_message(filters.private & filters.incoming, group=1)
async def quote_private_forward(client: PyrogramClient, message: pyrogram.types.Message):
    """私聊里直接转发消息给机器人即可生成语录 (quote-bot PM 流程)."""
    if message.forward_origin is None:
        return
    if message.from_user is not None and getattr(message.from_user, "is_self", False):
        return
    await _handle_q_command(client, message, "", mention_form=True)


@PyrogramClient.on_message(filters.regex(r"^/q_(\S+)"), group=0)
async def get_quote_cmd(client: PyrogramClient, message: pyrogram.types.Message):
    if not message.text:
        return
    match = re.match(r"^/q_(\S+)", message.text)
    if not match:
        return
    raw = match.group(1).split("@")[0]
    if not raw.isdigit():
        return
    quote = await database.get_quote_by_global_id(int(raw))
    if quote is None or not quote.img:
        return
    user = message.sender_chat or message.from_user
    if user is None or message.chat is None:
        return
    allowed = user.id in (quote.user_id, quote.qer_id) or message.chat.id == quote.chat_id
    if not allowed:
        try:
            allowed = (
                await database.get_association(user.id, quote.chat_id)
            ) is not None
        except Exception:
            allowed = False
    if not allowed:
        return
    chat_config = await database.get_chat_config(message.chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    if quote.delivery == "sticker" or quote.file_unique_id:
        up, down = await database.get_quote_vote_counts(quote.link)
        markup = build_quote_keyboard(
            rate_enabled=bool(quote.rate_enabled),
            up=up,
            down=down,
            quote_id=quote.global_id,
            use_irate=True,
        )
        try:
            await client.send_sticker(
                message.chat.id,
                sticker=quote.img,
                reply_to_message_id=message.id,
                reply_markup=markup,
            )
        except Exception:
            pass
    else:
        markup = utils.build_quote_reply_markup(quote)
        try:
            await client.send_photo(
                message.chat.id,
                photo=quote.img,
                reply_to_message_id=message.id,
                reply_markup=markup,
            )
        except Exception:
            pass


@PyrogramClient.on_message(
    pyrogram.filters.command("qrand") & pyrogram.filters.group, group=0
)
async def random_quote_cmd(client: PyrogramClient, message: pyrogram.types.Message):
    chat = message.chat
    user = message.sender_chat or message.from_user
    if not chat or not chat.id or not user:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    if not _check_rate_sync(client, message, chat.id, user.id, lang):
        return
    quote = await database.get_chat_random_top_quote(chat.id)
    if quote is None:
        await message.reply_text(_tr(lang, "bot.msg.quote.random_empty"))
        return
    if quote.delivery == "sticker" or quote.file_unique_id:
        up, down = await database.get_quote_vote_counts(quote.link)
        markup = build_quote_keyboard(
            rate_enabled=True,
            up=up,
            down=down,
        )
        try:
            await client.send_sticker(
                chat.id,
                sticker=quote.img,
                reply_to_message_id=message.id,
                reply_markup=markup,
            )
        except Exception:
            pass
    else:
        try:
            await client.send_photo(
                chat.id,
                photo=quote.img,
                reply_to_message_id=message.id,
                reply_markup=utils.build_quote_reply_markup(quote),
            )
        except Exception:
            pass


@PyrogramClient.on_message(filters.command("qtop") & filters.group, group=0)
async def quote_top_cmd(client: PyrogramClient, message: pyrogram.types.Message):
    chat = message.chat
    user = message.sender_chat or message.from_user
    if not chat or not user:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    buttons = [
        [
            InlineKeyboardButton(
                _tr(lang, "bot.msg.quote.top_open"),
                switch_inline_query_current_chat=f"top:{chat.id}",
            )
        ]
    ]
    await message.reply_text(
        _tr(lang, "bot.msg.quote.top_info"),
        parse_mode=enums.ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(buttons),
    )


@PyrogramClient.on_message(filters.command("qfind") & filters.group, group=0)
async def quote_find_cmd(client: PyrogramClient, message: pyrogram.types.Message):
    chat = message.chat
    user = message.sender_chat or message.from_user
    if not chat or not user:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    buttons = [
        [
            InlineKeyboardButton(
                _tr(lang, "bot.msg.quote.find_open"),
                switch_inline_query_current_chat=f"find:{chat.id} ",
            )
        ]
    ]
    text, entities = _html_to_entities(_tr(lang, "bot.msg.quote.find_info"))
    await _send_private_panel(
        client,
        message,
        text,
        entities=entities,
        reply_markup=InlineKeyboardMarkup(buttons),
    )


@PyrogramClient.on_message(filters.command("qp") & filters.group, group=0)
async def set_quote_probability(
    client: PyrogramClient, message: pyrogram.types.Message
):
    chat = message.chat
    user = message.sender_chat or message.from_user
    if not user or not chat or not chat.id:
        return
    chat_config = await database.get_chat_config(chat.id)
    if not chat_config:
        return
    if not await common.can_user_manage_bot_in_chat(user, chat):
        await message.reply_text(
            i18n.t("bot.msg.no_permission_group", locale=chat_config.lang)
        )
        return
    if not message.command or len(message.command) < 2:
        await message.reply_text(
            i18n.t("bot.msg.quote.probability_usage", locale=chat_config.lang)
        )
        return
    if not re.compile(
        r"""
^
[+-]?                # optional sign
(                    # group:
  \d+(\.\d*)?        # e.g., 123 or 123. or 123.45
  |\.\d+             # or .456
)
([eE][+-]?\d+)?      # optional exponent
$
""",
        re.VERBOSE,
    ).match(message.command[1]):
        await message.reply_text(
            i18n.t("bot.msg.quote.probability_invalid", locale=chat_config.lang)
        )
        return
    try:
        qp = float(message.command[1])
        if math.isnan(qp) or math.isinf(qp):
            raise ValueError("Invalid probability value")
    except ValueError:
        await message.reply_text(
            i18n.t("bot.msg.quote.probability_invalid", locale=chat_config.lang)
        )
        return
    if qp > 1:
        qp = 1.0
    elif qp < 0:
        qp = -1.0
    chat_config.quote_probability = qp
    await database.update_chat_config(chat=chat, config=chat_config)
    await message.reply_text(
        i18n.t(
            "bot.msg.group_config_saved",
            locale=chat_config.lang,
        )
    )


async def _send_private_panel(
    client: PyrogramClient,
    message: pyrogram.types.Message,
    text: str,
    entities=None,
    reply_markup=None,
):
    """仅命令发送者可见（Telegram ephemeral message，同 quote-bot）。"""
    chat = message.chat
    user = message.from_user
    if chat is None or chat.id is None:
        return None
    ephemeral_id = getattr(message, "ephemeral_message_id", None)
    if ephemeral_id and user is not None:
        try:
            return await client.send_message(
                chat.id,
                text,
                entities=entities,
                reply_markup=reply_markup,
                ephemeral_message_parameters=pyrogram.types.EphemeralMessageParameters(
                    receiver_user_id=user.id
                ),
                reply_parameters=pyrogram.types.ReplyParameters(
                    ephemeral_message_id=ephemeral_id
                ),
            )
        except Exception as e:
            logger.warning(
                f"ephemeral reply failed: {e.__class__.__name__}: {e}"
            )
            return None
    return await _reply_to(
        client,
        chat.id,
        text,
        getattr(message, "id", None),
        entities=entities,
        reply_markup=reply_markup,
    )


def _help_features_keyboard(lang: str, back: bool = True) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                _tr(lang, "bot.msg.quote.menu_features_btn_basics"),
                callback_data="qmenu:f_basics",
            ),
            InlineKeyboardButton(
                _tr(lang, "bot.msg.quote.menu_features_btn_colors"),
                callback_data="qmenu:f_colors",
            ),
        ],
        [
            InlineKeyboardButton(
                _tr(lang, "bot.msg.quote.menu_features_btn_media"),
                callback_data="qmenu:f_media",
            ),
            InlineKeyboardButton(
                _tr(lang, "bot.msg.quote.menu_features_btn_group"),
                callback_data="qmenu:f_group",
            ),
        ],
    ]
    if back:
        rows.append(
            [
                InlineKeyboardButton(
                    _tr(lang, "bot.msg.quote.menu_btn_back"),
                    callback_data="qmenu:features",
                )
            ]
        )
    return InlineKeyboardMarkup(rows)


@PyrogramClient.on_callback_query(filters.regex(r"^qmenu:"), group=0)
async def quote_help_menu_callback(
    client: PyrogramClient, query: pyrogram.types.CallbackQuery
):
    message = query.message
    user = query.from_user
    if message is None or message.chat is None or user is None:
        await query.answer()
        return
    action = str(query.data).split(":", 1)[1]
    if action == "features":
        text_key = "bot.msg.quote.menu_features_title"
        back = False
    elif action == "f_basics":
        text_key = "bot.msg.quote.menu_features_basics_title"
        back = True
    elif action == "f_colors":
        text_key = "bot.msg.quote.menu_features_colors_title"
        back = True
    elif action == "f_media":
        text_key = "bot.msg.quote.menu_features_media_title"
        back = True
    elif action == "f_group":
        text_key = "bot.msg.quote.menu_features_group_title"
        back = True
    else:
        await query.answer()
        return
    chat_config = await database.get_chat_config(message.chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    plain_text, _ = _html_to_entities(_tr(lang, text_key))
    markup = _help_features_keyboard(lang, back=back)
    ephemeral_id = getattr(message, "ephemeral_message_id", None)
    if ephemeral_id and user is not None and message.chat is not None:
        try:
            await client.edit_ephemeral_message_text(
                message.chat.id,
                user.id,
                ephemeral_id,
                _tr(lang, text_key),
                parse_mode=enums.ParseMode.HTML,
                reply_markup=markup,
            )
        except Exception:
            try:
                await client.edit_ephemeral_message_text(
                    message.chat.id,
                    user.id,
                    ephemeral_id,
                    plain_text,
                    reply_markup=markup,
                )
            except Exception:
                pass
    else:
        try:
            await query.edit_message_text(
                _tr(lang, text_key),
                parse_mode=enums.ParseMode.HTML,
                reply_markup=markup,
            )
        except Exception:
            await query.edit_message_text(plain_text, reply_markup=markup)
    await query.answer()
    if _is_group(message.chat) and not ephemeral_id:
        common.spawn(_auto_delete(message, 120), name="qhelp-auto-delete")


@PyrogramClient.on_message(filters.command("qhelp"), group=0)
async def quote_help_command(client: PyrogramClient, message: pyrogram.types.Message):
    chat = message.chat
    user = message.from_user
    if chat is None or chat.id is None:
        return
    if user is not None:
        chat_config = await database.get_chat_config(chat)
        user_config = await database.get_user_config(user)
        lang = _lang_of(chat_config, user_config)
    else:
        chat_config = await database.get_chat_config(chat)
        lang = chat_config.lang
    if _is_group(chat):
        text, entities = _html_to_entities(
            _tr(lang, "bot.msg.quote.menu_features_title")
        )
        reply = await _send_private_panel(
            client,
            message,
            text,
            entities=entities,
            reply_markup=_help_features_keyboard(lang, back=False),
        )
    else:
        text, entities = _html_to_entities(_tr(lang, "bot.msg.quote.help"))
        markup = None
        if client.me is not None and client.me.username:
            markup = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            _tr(lang, "bot.msg.quote.btn_add_group"),
                            url=f"https://t.me/{client.me.username}?startgroup=add",
                        )
                    ]
                ]
            )
        reply = await _reply_to(
            client,
            chat.id,
            text,
            message.id,
            entities=entities,
            reply_markup=markup,
        )
    if (
        _is_group(chat)
        and reply is not None
        and getattr(reply, "ephemeral_message_id", None) is None
    ):
        common.spawn(_auto_delete(reply, 120), name="qhelp-auto-delete")


async def _auto_delete(message, delay: int = 120):
    try:
        await asyncio.sleep(delay)
        await message.delete()
    except Exception:
        pass


# ---- settings commands -------------------------------------------------------


@PyrogramClient.on_message(filters.command("qcolor"), group=0)
async def quote_color_cmd(client: PyrogramClient, message: pyrogram.types.Message):
    user = message.sender_chat or message.from_user
    chat = message.chat
    if not user or not chat:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    if not await _require_admin(message, lang):
        return
    arg = " ".join(message.command[1:]).strip() if message.command else ""
    color = DEFAULT_BACKGROUND
    if arg:
        spec = parse_color(arg)
        if spec:
            color = build_background_color(spec)
    await _save_quote_settings(chat, user, _is_group(chat), "background_color", color)
    await message.reply_text(
        _tr(lang, "bot.msg.quote.qcolor_set", background=html.escape(color)),
        parse_mode=enums.ParseMode.HTML,
    )


@PyrogramClient.on_message(filters.command("qb"), group=0)
async def quote_brand_cmd(client: PyrogramClient, message: pyrogram.types.Message):
    user = message.sender_chat or message.from_user
    chat = message.chat
    if not user or not chat:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    if not await _require_admin(message, lang):
        return
    arg = (message.command[1].lower() if message.command and len(message.command) > 1 else "")
    brand = arg if arg in EMOJI_BRANDS else "apple"
    await _save_quote_settings(chat, user, _is_group(chat), "emoji_brand", brand)
    await message.reply_text(
        _tr(lang, "bot.msg.quote.qb_set", brand=html.escape(brand)),
        parse_mode=enums.ParseMode.HTML,
    )


@PyrogramClient.on_message(filters.command("qemoji"), group=0)
async def quote_emoji_cmd(client: PyrogramClient, message: pyrogram.types.Message):
    user = message.sender_chat or message.from_user
    chat = message.chat
    if not user or not chat:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    if not await _require_admin(message, lang):
        return
    arg = " ".join(message.command[1:])[:15].strip() if message.command else ""
    if arg.lower() == "clear":
        await _save_quote_settings(chat, user, _is_group(chat), "emoji_suffix", None)
        await message.reply_text(_tr(lang, "bot.msg.quote.qemoji_done"))
        return
    if arg.lower() == "random":
        await _save_quote_settings(chat, user, _is_group(chat), "emoji_suffix", "random")
        await message.reply_text(_tr(lang, "bot.msg.quote.qemoji_done"))
        return
    emojis = stickers.build_emoji_list(arg, None)
    emojis = [e for e in emojis if e != "🌟"]
    if not emojis:
        await message.reply_text(
            _tr(lang, "bot.msg.quote.qemoji_info"), parse_mode=enums.ParseMode.HTML
        )
        return
    await _save_quote_settings(
        chat, user, _is_group(chat), "emoji_suffix", "".join(emojis)
    )
    await message.reply_text(_tr(lang, "bot.msg.quote.qemoji_done"))


@PyrogramClient.on_message(filters.command("hidden"), group=0)
async def quote_hidden_cmd(client: PyrogramClient, message: pyrogram.types.Message):
    user = message.sender_chat or message.from_user
    chat = message.chat
    if not user or not chat:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    if not await _require_admin(message, lang):
        return
    if _is_group(chat):
        next_value = not chat_config.hidden
        await _save_quote_settings(chat, user, True, "hidden", next_value, section="chat")
    else:
        next_value = not user_config.hidden
        await _save_quote_settings(chat, user, False, "hidden", next_value, section="user")
    await message.reply_text(
        _tr(
            lang,
            "bot.msg.quote.hidden_settings_enable"
            if next_value
            else "bot.msg.quote.hidden_settings_disable",
        )
    )


@PyrogramClient.on_message(filters.command("privacy"), group=0)
async def quote_privacy_cmd(client: PyrogramClient, message: pyrogram.types.Message):
    user = message.sender_chat or message.from_user
    chat = message.chat
    if not user or not chat:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    if not await _require_admin(message, lang):
        return
    if _is_group(chat):
        next_value = not chat_config.privacy
        await _save_quote_settings(chat, user, True, "privacy", next_value, section="chat")
        key = (
            "privacy_settings_enable_group"
            if next_value
            else "privacy_settings_disable"
        )
    else:
        next_value = not user_config.privacy
        await _save_quote_settings(chat, user, False, "privacy", next_value, section="user")
        key = "privacy_settings_enable" if next_value else "privacy_settings_disable"
    await message.reply_text(_tr(lang, f"bot.msg.quote.{key}"))


@PyrogramClient.on_message(filters.command("qrate") & filters.group, group=0)
async def quote_rate_cmd(client: PyrogramClient, message: pyrogram.types.Message):
    user = message.sender_chat or message.from_user
    chat = message.chat
    if not user or not chat:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    if not await _require_admin(message, lang):
        return
    next_value = not chat_config.rate
    await _save_quote_settings(chat, user, True, "rate", next_value, section="chat")
    await message.reply_text(
        _tr(
            lang,
            "bot.msg.quote.rate_settings_enable"
            if next_value
            else "bot.msg.quote.rate_settings_disable",
        )
    )


@PyrogramClient.on_message(filters.command("qgab") & filters.group, group=0)
async def quote_gab_cmd(client: PyrogramClient, message: pyrogram.types.Message):
    user = message.sender_chat or message.from_user
    chat = message.chat
    if not user or not chat:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    if not await _require_admin(message, lang):
        return
    gab = int(message.command[1]) if message.command and len(message.command) > 1 and message.command[1].isdigit() else 0
    config = await database.get_chat_config(chat)
    config.random_quote_gab = gab
    config.quote_probability = (1.0 / gab) if gab > 0 else 0
    await database.update_chat_config(chat, config)
    await message.reply_text(_tr(lang, "bot.msg.quote.random_gab", gab=gab))


@PyrogramClient.on_message(filters.command("qarchive") & filters.group, group=0)
async def quote_archive_cmd(client: PyrogramClient, message: pyrogram.types.Message):
    user = message.sender_chat or message.from_user
    chat = message.chat
    if not user or not chat:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    if not await _require_admin(message, lang):
        return
    arg = (message.command[1].lower() if message.command and len(message.command) > 1 else "")
    if arg in ("on", "off"):
        next_value = arg == "on"
        await _save_quote_settings(
            chat, user, True, "archive_store_text", next_value, section="chat"
        )
        await message.reply_text(
            _tr(lang, f"bot.msg.quote.qarchive_{arg}")
        )
    elif not arg:
        await message.reply_text(
            _tr(
                lang,
                "bot.msg.quote.qarchive_status_on"
                if chat_config.archive_store_text
                else "bot.msg.quote.qarchive_status_off",
            ),
            parse_mode=enums.ParseMode.HTML,
        )
    else:
        await message.reply_text(
            _tr(lang, "bot.msg.quote.qarchive_usage"),
            parse_mode=enums.ParseMode.HTML,
        )


@PyrogramClient.on_message(filters.command("qforget") & filters.group, group=0)
async def quote_forget_cmd(client: PyrogramClient, message: pyrogram.types.Message):
    user = message.sender_chat or message.from_user
    chat = message.chat
    if not user or not chat:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    arg = " ".join(message.command[1:]) if message.command else ""
    match = re.search(r"#?(\d+)", arg)
    if not match:
        await message.reply_text(
            _tr(lang, "bot.msg.quote.qforget_usage"),
            parse_mode=enums.ParseMode.HTML,
        )
        return
    local_id = int(match.group(1))
    quote = await database.get_quote_by_local_id(chat.id, local_id)
    if quote is None:
        await message.reply_text(
            _tr(lang, "bot.msg.quote.qforget_not_found", local=local_id)
        )
        return
    if quote.forgotten_at is not None:
        await message.reply_text(
            _tr(lang, "bot.msg.quote.qforget_already_forgotten", local=local_id)
        )
        return
    if not quote.payload:
        await message.reply_text(
            _tr(lang, "bot.msg.quote.qforget_not_yet_archived", local=local_id)
        )
        return
    is_author = quote.user_id == user.id
    is_quoter = quote.qer_id == user.id
    is_admin = await common.can_user_manage_bot_in_chat(user, chat)
    if not (is_author or is_quoter or is_admin):
        await message.reply_text(_tr(lang, "bot.msg.quote.qforget_not_author"))
        return
    await database.forget_quote(quote.link)
    await message.reply_text(
        _tr(lang, "bot.msg.quote.qforget_forgotten", local=local_id)
    )


# ---- sticker pack commands --------------------------------------------------


@PyrogramClient.on_message(filters.command("qs"), group=0)
async def quote_save_sticker_cmd(
    client: PyrogramClient, message: pyrogram.types.Message
):
    user = message.sender_chat or message.from_user
    chat = message.chat
    if not user or not chat:
        return
    if not _is_group(chat):
        chat_config = await database.get_chat_config(chat)
        user_config = await database.get_user_config(user)
        lang = _lang_of(chat_config, user_config)
        await message.reply_text(_tr(lang, "bot.msg.quote.sticker_fstik"))
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    if not await _require_admin(message, lang):
        return
    reply = message.reply_to_message
    if reply is None:
        await message.reply_text(_tr(lang, "bot.msg.quote.sticker_empty_forward"))
        return
    source = stickers.pick_sticker_source(reply)
    if source is None:
        await message.reply_text(_tr(lang, "bot.msg.quote.sticker_empty_forward"))
        return
    if source.animated:
        await message.reply_text(_tr(lang, "bot.msg.quote.sticker_save_error_animated"))
        return
    data = await stickers.download_sticker_source(client, source)
    if data is None:
        await message.reply_text(_tr(lang, "bot.msg.quote.sticker_save_error_telegram"), parse_mode=enums.ParseMode.HTML)
        return
    try:
        webp = stickers.to_sticker_webp(data)
    except Exception:
        await message.reply_text(_tr(lang, "bot.msg.quote.sticker_save_error_telegram"), parse_mode=enums.ParseMode.HTML)
        return
    arg = " ".join(message.command[1:]).strip() if message.command else ""
    emojis = stickers.build_emoji_list(arg, source.emoji)
    owner = chat_config.sticker_set_owner
    if owner is None:
        owner = await stickers.resolve_pack_owner(client, chat.id) or user.id
    pack_name = chat_config.sticker_set_name
    create = not bool(pack_name)
    if create:
        pack_name = stickers.new_pack_name(chat.id, client.me.username if client.me else "bot")
    try:
        await stickers.add_to_sticker_set(
            client,
            owner_id=owner,
            name=pack_name,
            title=f"{(chat.title or 'Group')[:40]} pack by @{client.me.username if client.me else 'bot'}",
            chat_id=chat.id,
            webp_bytes=webp,
            emojis=emojis,
            create=create,
        )
    except Exception as e:
        logger.warning(f"sticker save failed: {e.__class__.__name__}: {e}")
        await message.reply_text(
            _tr(lang, "bot.msg.quote.sticker_save_error_telegram"),
            parse_mode=enums.ParseMode.HTML,
        )
        return
    if create:
        config = await database.get_chat_config(chat)
        config.sticker_set_name = pack_name
        config.sticker_set_owner = owner
        await database.update_chat_config(chat, config)
    await message.reply_text(
        _tr(
            lang,
            "bot.msg.quote.sticker_save_suc",
            link=f"{stickers.STICKER_LINK}{pack_name}",
        ),
        parse_mode=enums.ParseMode.HTML,
    )


@PyrogramClient.on_message(filters.command("qd") & filters.group, group=0)
async def quote_delete_sticker_cmd(
    client: PyrogramClient, message: pyrogram.types.Message
):
    user = message.sender_chat or message.from_user
    chat = message.chat
    if not user or not chat:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    if not await _require_admin(message, lang):
        return
    reply = message.reply_to_message
    if reply is None or getattr(reply, "sticker", None) is None:
        await message.reply_text(_tr(lang, "bot.msg.quote.sticker_delete_empty_reply"))
        return
    sticker = reply.sticker
    pack_name = chat_config.sticker_set_name
    if pack_name and getattr(sticker, "set_name", None) == pack_name:
        try:
            await stickers.remove_sticker_from_set(client, sticker.file_id)
            await message.reply_text(
                _tr(
                    lang,
                    "bot.msg.quote.sticker_delete_suc",
                    link=f"{stickers.STICKER_LINK}{pack_name}",
                ),
                parse_mode=enums.ParseMode.HTML,
            )
        except Exception as e:
            logger.warning(f"sticker delete failed: {e.__class__.__name__}: {e}")
            await message.reply_text(
                _tr(
                    lang,
                    "bot.msg.quote.sticker_delete_error_telegram",
                    reason=_tr(lang, "bot.msg.quote.sticker_delete_error_generic"),
                ),
                parse_mode=enums.ParseMode.HTML,
            )
        return
    removed = False
    if getattr(sticker, "file_unique_id", None):
        removed = await database.delete_quote_by_file_unique_id(sticker.file_unique_id)
    if removed:
        await message.reply_text(_tr(lang, "bot.msg.quote.sticker_delete_random_suc"))
    else:
        await message.reply_text(_tr(lang, "bot.msg.quote.sticker_delete_random_not_found"))


@PyrogramClient.on_message(filters.command("qpos") & filters.group, group=0)
async def quote_move_sticker_cmd(
    client: PyrogramClient, message: pyrogram.types.Message
):
    user = message.sender_chat or message.from_user
    chat = message.chat
    if not user or not chat:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    if not await _require_admin(message, lang):
        return
    reply = message.reply_to_message
    sticker = getattr(reply, "sticker", None) if reply else None
    pack_name = chat_config.sticker_set_name
    arg = " ".join(message.command[1:]).strip() if message.command else ""
    position = int(arg) if arg.isdigit() else 0
    if (
        sticker is None
        or not pack_name
        or getattr(sticker, "set_name", None) != pack_name
        or position < 1
    ):
        await message.reply_text(
            _tr(lang, "bot.msg.quote.sticker_move_usage"),
            parse_mode=enums.ParseMode.HTML,
        )
        return
    try:
        await stickers.move_sticker_in_set(client, sticker.file_id, position - 1)
    except Exception as e:
        logger.warning(f"sticker move failed: {e.__class__.__name__}: {e}")
        await message.reply_text(
            _tr(lang, "bot.msg.quote.sticker_save_error_telegram"),
            parse_mode=enums.ParseMode.HTML,
        )
        return
    await message.reply_text(
        _tr(
            lang,
            "bot.msg.quote.sticker_move_suc",
            position=position,
            link=f"{stickers.STICKER_LINK}{pack_name}",
        ),
        parse_mode=enums.ParseMode.HTML,
    )


@PyrogramClient.on_message(filters.command("qdrand") & filters.group, group=0)
async def quote_delete_random_cmd(
    client: PyrogramClient, message: pyrogram.types.Message
):
    user = message.sender_chat or message.from_user
    chat = message.chat
    if not user or not chat:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    if not await _require_admin(message, lang):
        return
    reply = message.reply_to_message
    sticker = getattr(reply, "sticker", None) if reply else None
    if sticker is None:
        await message.reply_text(_tr(lang, "bot.msg.quote.sticker_delete_empty_reply"))
        return
    removed = (
        await database.delete_quote_by_file_unique_id(sticker.file_unique_id)
        if getattr(sticker, "file_unique_id", None)
        else False
    )
    await message.reply_text(
        _tr(
            lang,
            "bot.msg.quote.sticker_delete_random_suc"
            if removed
            else "bot.msg.quote.sticker_delete_random_not_found",
        )
    )


# ---- legacy /d delete and quote management callbacks ------------------------


def _parse_delete_ids(command: list[str] | None) -> list[int] | None:
    if not command or len(command) < 2:
        return None
    raw = " ".join(command[1:]).replace("，", ",")
    parts = [part.strip() for part in raw.split(",")]
    if not parts or any(not part or not part.isdigit() for part in parts):
        return None
    ids: list[int] = []
    for part in parts:
        value = int(part)
        if value not in ids:
            ids.append(value)
    return ids


def _delete_summary_text(
    lang: str,
    deleted: list[int],
    missing: list[int],
    denied: list[int],
    invalid: list[int],
) -> str:
    lines: list[str] = []
    if deleted:
        lines.append(
            i18n.t("bot.msg.quote.deleted_count", locale=lang).format(
                count=len(deleted)
            )
        )
    if missing:
        lines.append(
            i18n.t("bot.msg.quote.delete_missing", locale=lang).format(
                ids=", ".join(str(i) for i in missing)
            )
        )
    if denied:
        lines.append(
            i18n.t("bot.msg.quote.delete_denied", locale=lang).format(
                ids=", ".join(str(i) for i in denied)
            )
        )
    if invalid:
        lines.append(
            i18n.t("bot.msg.quote.delete_invalid_ids", locale=lang).format(
                ids=", ".join(str(i) for i in invalid)
            )
        )
    return "\n".join(lines)


@PyrogramClient.on_message(
    pyrogram.filters.command("d") & pyrogram.filters.group, group=0
)
async def delete_quote_in_chat(client: PyrogramClient, message: pyrogram.types.Message):
    chat = message.chat
    user = message.sender_chat or message.from_user
    if not chat or not chat.id or not user:
        return
    chat_config = await database.get_chat_config(chat.id)
    ids = _parse_delete_ids(message.command)
    if ids is None:
        await message.reply_text(
            i18n.t("bot.msg.quote.delete_usage", locale=chat_config.lang)
        )
        return

    is_admin = await common.can_user_manage_bot_in_chat(user, chat)
    deleted: list[int] = []
    missing: list[int] = []
    denied: list[int] = []
    invalid: list[int] = []
    single_denied_key = "only_delete_self"
    for quote_id in ids:
        quote = await database.get_quote_by_global_id(quote_id)
        if not quote:
            missing.append(quote_id)
            continue
        if user.id not in (quote.user_id, quote.qer_id):
            if not is_admin:
                denied.append(quote_id)
                single_denied_key = "only_delete_self"
                continue
            result = common.parse_msg_link(quote.link)
            if not result:
                invalid.append(quote_id)
                continue
            quote_chat_id, _ = result
            if quote_chat_id != chat.id:
                denied.append(quote_id)
                single_denied_key = "only_delete_or_group"
                continue
        await database.delete_quote(quote.link)
        deleted.append(quote_id)

    if len(ids) == 1:
        if missing:
            await message.reply_text(
                i18n.t("bot.msg.quote.not_found", locale=chat_config.lang)
            )
        elif denied:
            await message.reply_text(
                i18n.t(f"bot.msg.quote.{single_denied_key}", locale=chat_config.lang)
            )
        elif invalid:
            await message.reply_text(
                i18n.t("bot.msg.quote.invalid_link", locale=chat_config.lang)
            )
        else:
            await message.reply_text(
                i18n.t("bot.msg.quote.deleted", locale=chat_config.lang)
            )
        return
    await message.reply_text(
        _delete_summary_text(
            chat_config.lang, deleted, missing, denied, invalid
        )
    )


@PyrogramClient.on_message(
    pyrogram.filters.command("d") & pyrogram.filters.private, group=0
)
async def delete_quote_in_private(
    client: PyrogramClient, message: pyrogram.types.Message
):
    user = message.from_user
    if not user:
        return
    user_config = await database.get_user_config(user.id)
    ids = _parse_delete_ids(message.command)
    if ids is None:
        await message.reply_text(
            i18n.t("bot.msg.quote.delete_usage", locale=user_config.lang)
        )
        return

    deleted: list[int] = []
    missing: list[int] = []
    denied: list[int] = []
    invalid: list[int] = []
    for quote_id in ids:
        quote = await database.get_quote_by_global_id(quote_id)
        if not quote:
            missing.append(quote_id)
            continue
        result = common.parse_msg_link(quote.link)
        if not result:
            invalid.append(quote_id)
            continue
        quote_chat_id, _ = result
        if user.id not in (quote.user_id, quote.qer_id) and not (
            await common.can_user_manage_bot_in_chat(user, quote_chat_id)
        ):
            denied.append(quote_id)
            continue
        await database.delete_quote(quote.link)
        deleted.append(quote_id)

    if len(ids) == 1:
        if missing:
            await message.reply_text(
                i18n.t("bot.msg.quote.not_found", locale=user_config.lang)
            )
        elif invalid:
            await message.reply_text(
                i18n.t("bot.msg.quote.invalid_link", locale=user_config.lang)
            )
        elif denied:
            await message.reply_text(
                i18n.t(
                    "bot.msg.quote.only_delete_self_or_admin_in_group",
                    locale=user_config.lang,
                )
            )
        else:
            await message.reply_text(
                i18n.t("bot.msg.quote.deleted", locale=user_config.lang)
            )
        return
    await message.reply_text(
        _delete_summary_text(user_config.lang, deleted, missing, denied, invalid)
    )


@PyrogramClient.on_message(
    ~pyrogram.filters.command("") & pyrogram.filters.group, group=1
)
async def random_quote(client: PyrogramClient, message: pyrogram.types.Message):
    """尝试主动发送引用消息"""
    chat = message.chat
    if not chat or not chat.id:
        return
    chat_config = await database.get_chat_config(chat.id)
    pb = chat_config.quote_probability
    if pb <= 0:
        if chat_config.random_quote_gab <= 0:
            return
        pb = 1.0 / chat_config.random_quote_gab
    if not common.random_chance(pb):
        return
    quote = await database.get_chat_random_quote(chat.id)
    if not quote or not quote.img:
        return
    try:
        if quote.delivery == "sticker" or quote.file_unique_id:
            up, down = await database.get_quote_vote_counts(quote.link)
            markup = build_quote_keyboard(
                rate_enabled=bool(quote.rate_enabled),
                up=up,
                down=down,
            )
            await client.send_sticker(
                chat_id=chat.id,
                sticker=quote.img,
                message_thread_id=message.message_thread_id,
                reply_markup=markup,
            )
        else:
            await client.copy_message(
                chat_id=chat.id,
                from_chat_id=quote.chat_id,
                message_id=quote.message_id,
                message_thread_id=message.message_thread_id,
                reply_markup=utils.build_quote_reply_markup(quote),
            )
    except Exception:
        return
    if pb <= app_config.coin_add_on_randquote_max_pb and common.random_chance(
        app_config.coin_add_chance_on_randquote
    ):
        try:
            await database.add_user_coins(quote.user_id, 16 * random.randint(1, 9))
        except Exception:
            pass


@PyrogramClient.on_callback_query(pyrogram.filters.regex(r"^user_quote_manage"))
async def user_quote_manage(
    client: PyrogramClient, query: pyrogram.types.CallbackQuery
):
    user = query.from_user
    data = str(query.data)
    user_config = await database.get_user_config(user)
    lang = user_config.lang
    page = int(data.split(" ")[-1]) if len(data.split(" ")) > 1 else 1
    page_size = 5
    count = await database.get_user_quote_count(user.id)
    max_page = math.ceil(count / page_size)
    if count == 0:
        text = (
            i18n.t("bot.msg.quote.user_all_deleted", locale=lang)
            if "delete_user_quote" in data
            else i18n.t("bot.msg.quote.user_no_quote", locale=lang)
        )
        await query.edit_message_text(
            text,
            reply_markup=pyrogram.types.InlineKeyboardMarkup(
                [
                    [
                        pyrogram.types.InlineKeyboardButton(
                            i18n.t("bot.button.back", locale=lang),
                            callback_data="back_home",
                        )
                    ]
                ]
            ),
        )
        return
    if page > max_page or page < 1:
        await query.answer(
            i18n.t("bot.msg.quote.page_invalid", locale=lang),
            show_alert=True,
        )
        return
    text = (
        i18n.t("bot.msg.quote.user_quote_list_head", locale=lang).format(
            count=count,
            page=page,
            max_page=max_page,
        )
        + "\n"
    )
    quotes = await database.get_user_quotes_page(user.id, page, page_size)
    keyboard, line = [], []
    for index, quote in enumerate(quotes):
        quote_content = (
            html.escape(quote.text[:100])
            if quote.text
            else i18n.t("bot.msg.quote.no_text", locale=lang)
        )
        text += f"{index + 1}. <a href={quote.link}>{quote_content}</a>\n\n"

        line.append(
            pyrogram.types.InlineKeyboardButton(
                text=f"{index + 1}",
                callback_data=f"delete_user_quote {quote.link} {str(page)}",
            )
        )
    keyboard.append(line)
    keyboard.append(
        [
            pyrogram.types.InlineKeyboardButton(
                i18n.t("bot.button.page_prev", locale=lang),
                callback_data=f"user_quote_manage {page - 1}",
            ),
            pyrogram.types.InlineKeyboardButton(
                i18n.t("bot.button.back", locale=lang),
                callback_data="back_home",
            ),
            pyrogram.types.InlineKeyboardButton(
                i18n.t("bot.button.page_next", locale=lang),
                callback_data=f"user_quote_manage {page + 1}",
            ),
        ]
    )
    await query.edit_message_text(
        text,
        parse_mode=pyrogram.enums.ParseMode.HTML,
        reply_markup=pyrogram.types.InlineKeyboardMarkup(keyboard),
    )


@PyrogramClient.on_callback_query(pyrogram.filters.regex(r"^delete_user_quote"))
async def delete_user_quote(
    client: PyrogramClient, query: pyrogram.types.CallbackQuery
):
    user = query.from_user
    data = str(query.data)
    user_config = await database.get_user_config(user)
    lang = user_config.lang
    parts = data.split(" ")
    quote_link = parts[1]
    await database.delete_quote(quote_link)
    await query.answer(
        i18n.t("bot.msg.quote.deleted", locale=lang),
    )
    await user_quote_manage(
        client,
        query,
    )


# ---- rating callbacks --------------------------------------------------------


@PyrogramClient.on_callback_query(pyrogram.filters.regex(r"^rate:"))
async def rate_quote_callback(
    client: PyrogramClient, query: pyrogram.types.CallbackQuery
):
    data = str(query.data)
    rate_name = data.split(":", 1)[1] if ":" in data else ""
    if rate_name not in ("👍", "👎"):
        await query.answer()
        return
    user = query.from_user
    message = query.message
    if message is None:
        await query.answer()
        return
    sticker = getattr(message, "sticker", None) or getattr(message, "document", None)
    unique_id = getattr(sticker, "file_unique_id", None) if sticker else None
    if not unique_id:
        await query.answer()
        return
    quote = await database.get_quote_by_file_unique_id(unique_id)
    if quote is None:
        await query.answer()
        return
    chat_id = message.chat.id if message.chat else quote.chat_id
    user_config = await database.get_user_config(user)
    lang = user_config.lang
    result = await database.toggle_quote_vote(
        quote.link, user.id, 1 if rate_name == "👍" else -1
    )
    if result is None:
        await query.answer()
        return
    _, up, down, new_value = result
    rated = new_value != 0
    await query.answer(
        _tr(
            lang,
            "bot.msg.quote.rate_vote_rated" if rated else "bot.msg.quote.rate_vote_back",
            rate_name=rate_name,
        )
        if rated
        else _tr(lang, "bot.msg.quote.rate_vote_back"),
    )
    markup = build_quote_keyboard(
        rate_enabled=True,
        up=up,
        down=down,
    )
    try:
        await query.edit_message_reply_markup(reply_markup=markup)
    except Exception:
        pass


@PyrogramClient.on_callback_query(pyrogram.filters.regex(r"^irate:"))
async def irate_quote_callback(
    client: PyrogramClient, query: pyrogram.types.CallbackQuery
):
    parts = str(query.data).split(":")
    if len(parts) != 3:
        await query.answer()
        return
    _, quote_id_raw, rate_name = parts
    if not quote_id_raw.isdigit() or rate_name not in ("👍", "👎"):
        await query.answer()
        return
    user = query.from_user
    quote = await database.get_quote_by_global_id(int(quote_id_raw))
    if quote is None:
        await query.answer()
        return
    user_config = await database.get_user_config(user)
    lang = user_config.lang
    result = await database.toggle_quote_vote(
        quote.link, user.id, 1 if rate_name == "👍" else -1
    )
    if result is None:
        await query.answer()
        return
    _, up, down, new_value = result
    await query.answer(
        _tr(lang, "bot.msg.quote.rate_vote_rated", rate_name=rate_name)
        if new_value != 0
        else _tr(lang, "bot.msg.quote.rate_vote_back")
    )
    markup = build_quote_keyboard(
        rate_enabled=True,
        up=up,
        down=down,
        quote_id=quote.global_id,
        use_irate=True,
    )
    try:
        await query.edit_message_reply_markup(reply_markup=markup)
    except Exception:
        pass


# ---- /qsettings menu (ported from quote-bot settings/menu.ts) ----------------

QSET_FORMATS = ("sticker", "image", "png")
QSET_PARTIAL_MODES = ("framed", "plain", "off")
QSET_STYLES = ("glass", "classic")
QSET_BACKDROPS = ("doodle", "mesh", "aurora")
QSET_BRANDS = ("apple", "google", "twitter", "joypixels", "blob")
QSET_GAB_PRESETS = (0, 200, 800, 2000)
QSET_GAB_KEYS = {0: "off", 200: "often", 800: "sometimes", 2000: "rarely"}
QSET_SUFFIX_PRESETS = ("💜", "🔥", "😎", "🤣", "✨", "🥲", "🤔", "💀")
QSET_TOGGLE_FIELDS = {
    "media": "media",
    "reply": "show_reply",
    "crop": "crop",
    "sendertag": "sender_tag",
    "privacy": "privacy",
    "hidden": "hidden",
    "rate": "rate",
    "archive": "archive",
}


@dataclass
class QuoteSettingsView:
    scope: str
    partial_mode: str = "framed"
    format: str = "sticker"
    color: str = DEFAULT_BACKGROUND
    brand: str = "apple"
    style: str = "glass"
    backdrop: str = "doodle"
    suffix: str = DEFAULT_STICKER_EMOJI
    gab: int = 0
    media: bool = False
    show_reply: bool = False
    crop: bool = False
    sender_tag: bool = True
    privacy: bool = False
    hidden: bool = True
    rate: bool = False
    archive: bool = False


def _resolve_settings_view(
    chat_config, user_config, group: bool
) -> QuoteSettingsView:
    if group:
        q = chat_config.quote
        return QuoteSettingsView(
            scope="group",
            partial_mode=q.partial_mode or "framed",
            format=q.format or "sticker",
            color=q.background_color or DEFAULT_BACKGROUND,
            brand=q.emoji_brand or "apple",
            style=q.style or "glass",
            backdrop=q.backdrop or "doodle",
            suffix=q.emoji_suffix or DEFAULT_STICKER_EMOJI,
            gab=chat_config.random_quote_gab,
            media=_pick_bool(False, q.media),
            show_reply=_pick_bool(False, q.show_reply),
            crop=_pick_bool(False, q.crop),
            sender_tag=_pick_bool(True, q.sender_tag),
            privacy=chat_config.privacy,
            hidden=chat_config.hidden,
            rate=chat_config.rate,
            archive=chat_config.archive_store_text,
        )
    q = user_config.quote
    return QuoteSettingsView(
        scope="user",
        partial_mode=q.partial_mode or "framed",
        format=q.format or "sticker",
        color=q.background_color or DEFAULT_BACKGROUND,
        brand=q.emoji_brand or "apple",
        style=q.style or "glass",
        backdrop=q.backdrop or "doodle",
        suffix=q.emoji_suffix or DEFAULT_STICKER_EMOJI,
        gab=0,
        media=_pick_bool(False, q.media),
        show_reply=_pick_bool(False, q.show_reply),
        crop=_pick_bool(False, q.crop),
        sender_tag=_pick_bool(True, q.sender_tag),
        privacy=user_config.privacy,
        hidden=user_config.hidden,
        rate=False,
        archive=False,
    )


def _qset_cycle(values, current):
    if current not in values:
        return values[0]
    return values[(values.index(current) + 1) % len(values)]


def _qset_onoff(lang: str, value: bool) -> str:
    return _tr(lang, "bot.msg.quote.qs-on" if value else "bot.msg.quote.qs-off")


def _qset_color_swatch(value: str) -> str:
    for swatch, preset in COLOR_PRESETS:
        if preset == value:
            return swatch
    return "🎨"


def _qset_main_keyboard(view: QuoteSettingsView, lang: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                _tr(lang, "bot.msg.quote.qs-cat-appearance"),
                callback_data="qset:cat:appearance",
            ),
            InlineKeyboardButton(
                _tr(lang, "bot.msg.quote.qs-cat-content"),
                callback_data="qset:cat:content",
            ),
        ]
    ]
    privacy_row = [
        InlineKeyboardButton(
            _tr(lang, "bot.msg.quote.qs-cat-privacy"),
            callback_data="qset:cat:privacy",
        )
    ]
    if view.scope == "group":
        privacy_row.append(
            InlineKeyboardButton(
                _tr(lang, "bot.msg.quote.qs-cat-group"),
                callback_data="qset:cat:group",
            )
        )
    rows.append(privacy_row)
    rows.append(
        [
            InlineKeyboardButton(
                _tr(lang, "bot.msg.quote.qs-btn-reset"), callback_data="qset:reset"
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                _tr(lang, "bot.msg.quote.menu-btn-language"),
                callback_data="qset:lang",
            )
        ]
    )
    return InlineKeyboardMarkup(rows)


def _qset_category_keyboard(
    cat: str, view: QuoteSettingsView, lang: str
) -> InlineKeyboardMarkup:
    on_off = lambda value: _qset_onoff(lang, value)  # noqa: E731
    rows: list[list[InlineKeyboardButton]] = []
    if cat == "appearance":
        rows.append(
            [
                InlineKeyboardButton(
                    f"{_tr(lang, 'bot.msg.quote.qs-row-format')}: "
                    f"{_tr(lang, f'bot.msg.quote.qs-format-{view.format}')}",
                    callback_data="qset:cycle:format",
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    f"{_tr(lang, 'bot.msg.quote.qs-row-style')}: "
                    f"{_tr(lang, f'bot.msg.quote.qs-style-{view.style}')}",
                    callback_data="qset:cycle:style",
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    f"{_tr(lang, 'bot.msg.quote.qs-row-backdrop')}: "
                    f"{_tr(lang, f'bot.msg.quote.qs-backdrop-{view.backdrop}')}",
                    callback_data="qset:cycle:backdrop",
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    f"{_tr(lang, 'bot.msg.quote.qs-row-color')}: "
                    f"{_qset_color_swatch(view.color)}",
                    callback_data="qset:color",
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    f"{_tr(lang, 'bot.msg.quote.qs-row-brand')}: {view.brand.capitalize()}",
                    callback_data="qset:cycle:brand",
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    f"{_tr(lang, 'bot.msg.quote.qs-row-suffix')}: {view.suffix}",
                    callback_data="qset:suffix",
                )
            ]
        )
    elif cat == "content":
        rows.append(
            [
                InlineKeyboardButton(
                    f"{_tr(lang, 'bot.msg.quote.qs-row-partial')}: "
                    f"{_tr(lang, f'bot.msg.quote.qs-partial-{view.partial_mode}')}",
                    callback_data="qset:cycle:partial",
                )
            ]
        )
        for key, label_key, value in (
            ("reply", "qs-row-reply", view.show_reply),
            ("media", "qs-row-media", view.media),
            ("crop", "qs-row-crop", view.crop),
            ("sendertag", "qs-row-sendertag", view.sender_tag),
        ):
            rows.append(
                [
                    InlineKeyboardButton(
                        f"{_tr(lang, f'bot.msg.quote.{label_key}')}: {on_off(value)}",
                        callback_data=f"qset:toggle:{key}",
                    )
                ]
            )
    elif cat == "privacy":
        for key, label_key, value in (
            ("privacy", "qs-row-privacy", view.privacy),
            ("hidden", "qs-row-hidden", view.hidden),
        ):
            rows.append(
                [
                    InlineKeyboardButton(
                        f"{_tr(lang, f'bot.msg.quote.{label_key}')}: {on_off(value)}",
                        callback_data=f"qset:toggle:{key}",
                    )
                ]
            )
    elif cat == "group":
        gab_label = QSET_GAB_KEYS.get(view.gab) or str(view.gab)
        gab_text = (
            _tr(lang, f"bot.msg.quote.qs-gab-{gab_label}")
            if view.gab in QSET_GAB_KEYS
            else gab_label
        )
        rows.append(
            [
                InlineKeyboardButton(
                    f"{_tr(lang, 'bot.msg.quote.qs-row-rate')}: {on_off(view.rate)}",
                    callback_data="qset:toggle:rate",
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    f"{_tr(lang, 'bot.msg.quote.qs-row-gab')}: {gab_text}",
                    callback_data="qset:cycle:gab",
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    f"{_tr(lang, 'bot.msg.quote.qs-row-archive')}: {on_off(view.archive)}",
                    callback_data="qset:toggle:archive",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                _tr(lang, "bot.msg.quote.menu-btn-back"), callback_data="qset:open"
            )
        ]
    )
    return InlineKeyboardMarkup(rows)


def _qset_color_keyboard(lang: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for index, (swatch, _value) in enumerate(COLOR_PRESETS):
        row.append(
            InlineKeyboardButton(swatch, callback_data=f"qset:color:set:{index}")
        )
        if index % 5 == 4:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append(
        [
            InlineKeyboardButton(
                _tr(lang, "bot.msg.quote.menu-btn-back"),
                callback_data="qset:cat:appearance",
            )
        ]
    )
    return InlineKeyboardMarkup(rows)


def _qset_suffix_keyboard(lang: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for index, emoji in enumerate(QSET_SUFFIX_PRESETS):
        row.append(
            InlineKeyboardButton(emoji, callback_data=f"qset:suffix:set:{index}")
        )
        if index % 4 == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append(
        [
            InlineKeyboardButton(
                _tr(lang, "bot.msg.quote.menu-btn-back"),
                callback_data="qset:cat:appearance",
            )
        ]
    )
    return InlineKeyboardMarkup(rows)


def _qset_language_keyboard(lang: str) -> InlineKeyboardMarkup:
    locales = sorted(i18n.get_available_locales())
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for index, code in enumerate(locales):
        row.append(InlineKeyboardButton(code, callback_data=f"qset:lang:{code}"))
        if index % 2 == 1:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append(
        [
            InlineKeyboardButton(
                _tr(lang, "bot.msg.quote.menu-btn-back"),
                callback_data="qset:open",
            )
        ]
    )
    return InlineKeyboardMarkup(rows)


def _qset_is_rich(message) -> bool:
    if message is None:
        return False
    if getattr(message, "rich_message", None) is not None:
        return True
    return bool(
        getattr(message, "ephemeral_message_id", None)
        and getattr(message, "reply_markup", None) is None
    )


def _rich_escape(value: str) -> str:
    return html.escape(value, quote=True)


def _rich_button_row(buttons: list[dict]) -> str:
    parts = []
    for button in buttons:
        style = f' style="{button["style"]}"' if button.get("style") else ""
        if button.get("url"):
            parts.append(
                f'<tg-button type="url"{style} url="{_rich_escape(button["url"])}">'
                f'{_rich_escape(button["text"])}</tg-button>'
            )
        else:
            parts.append(
                f'<tg-button type="callback_data"{style} '
                f'data="{_rich_escape(button.get("data", ""))}">'
                f'{_rich_escape(button["text"])}</tg-button>'
            )
    return "<tg-button-row>" + "".join(parts) + "</tg-button-row>"


def _rich_rows_from_keyboard(kb: InlineKeyboardMarkup, view: QuoteSettingsView):
    rows: list[list[dict]] = []
    for inline_row in kb.inline_keyboard[:-1]:
        row: list[dict] = []
        for button in inline_row:
            data = getattr(button, "callback_data", None)
            if data is None:
                continue
            item = {"text": button.text, "data": data}
            if data.startswith("qset:toggle:"):
                key = data.split(":", 2)[2]
                field = QSET_TOGGLE_FIELDS.get(key)
                if field and getattr(view, field, False):
                    item["style"] = "success"
            row.append(item)
        if row:
            rows.append(row)
    return rows


def _rich_panel_body(text: str) -> str:
    lines = [line.strip() for line in text.split("\n")[1:] if line.strip()]
    items = [line for line in lines if line.startswith("•")]
    paras = [line for line in lines if not line.startswith("•")]
    body = "".join(f"<p>{line}</p>" for line in paras)
    if items:
        lis = "".join(
            f"<li>{line[1:].strip()}</li>" for line in items
        )
        body += f"<ul>{lis}</ul>"
    return body


def _build_rich_menu(
    view: QuoteSettingsView,
    lang: str,
    *,
    open_cat: str | None = None,
    picker: str | None = None,
) -> str:
    title_lines = _tr(lang, "bot.msg.quote.qs-title").split("\n")
    title = title_lines[0].replace("<b>", "").replace("</b>", "").strip()
    parts = [f"<h3>{title}</h3>"]
    for line in title_lines[1:]:
        line = line.strip()
        if line:
            parts.append(f"<p>{line}</p>")
    cats = ["appearance", "content", "privacy"]
    if view.scope == "group":
        cats.append("group")
    for cat in cats:
        kb = _qset_category_keyboard(cat, view, lang)
        rows = _rich_rows_from_keyboard(kb, view)
        if cat == "appearance" and picker in ("color", "suffix"):
            target = "qset:color" if picker == "color" else "qset:suffix"
            grid_kb = (
                _qset_color_keyboard(lang)
                if picker == "color"
                else _qset_suffix_keyboard(lang)
            )
            grid_rows = _rich_rows_from_keyboard(grid_kb, view)
            expanded: list[list[dict]] = []
            for row in rows:
                if any(item.get("data") == target for item in row):
                    expanded.extend(grid_rows)
                else:
                    expanded.append(row)
            rows = expanded
        is_open = open_cat == cat or (
            cat == "appearance" and picker in ("color", "suffix")
        )
        help_html = (
            f"<details><summary>{_rich_escape(_tr(lang, 'bot.msg.quote.qs-help'))}</summary>"
            f"{_rich_panel_body(_tr(lang, f'bot.msg.quote.qs-cat-{cat}-desc'))}</details>"
        )
        rows_html = "".join(_rich_button_row(row) for row in rows)
        cat_label = _rich_escape(_tr(lang, f"bot.msg.quote.qs-cat-{cat}"))
        parts.append(
            f"<details{' open' if is_open else ''}><summary>{cat_label}</summary>"
            f"{rows_html}{help_html}</details>"
        )
    if picker == "lang":
        for row in _rich_rows_from_keyboard(_qset_language_keyboard(lang), view):
            parts.append(_rich_button_row(row))
    parts.append(
        _rich_button_row(
            [
                {
                    "text": _tr(lang, "bot.msg.quote.qs-btn-reset"),
                    "data": "qset:reset",
                    "style": "danger",
                },
                {
                    "text": _tr(lang, "bot.msg.quote.menu-btn-language"),
                    "data": "qset:lang",
                },
            ]
        )
    )
    return "".join(parts)


async def _qset_edit(
    client: PyrogramClient,
    query: pyrogram.types.CallbackQuery,
    text: str,
    reply_markup: InlineKeyboardMarkup,
):
    message = query.message
    user = query.from_user
    if message is None or message.chat is None or user is None:
        return
    plain_text, entities = _html_to_entities(text)
    ephemeral_id = getattr(message, "ephemeral_message_id", None)
    if ephemeral_id:
        try:
            await client.edit_ephemeral_message_text(
                message.chat.id,
                user.id,
                ephemeral_id,
                plain_text,
                entities=entities,
                reply_markup=reply_markup,
            )
            return
        except Exception:
            return
    try:
        await query.edit_message_text(
            text,
            parse_mode=enums.ParseMode.HTML,
            reply_markup=reply_markup,
        )
    except Exception:
        try:
            await query.edit_message_text(plain_text, reply_markup=reply_markup)
        except Exception:
            pass


async def _qset_edit_rich(
    client: PyrogramClient,
    query: pyrogram.types.CallbackQuery,
    view: QuoteSettingsView,
    lang: str,
    *,
    open_cat: str | None = None,
    picker: str | None = None,
):
    message = query.message
    user = query.from_user
    if message is None or message.chat is None or user is None:
        return
    rich_html = _build_rich_menu(view, lang, open_cat=open_cat, picker=picker)
    rich = pyrogram.types.InputRichMessage(html=rich_html)
    ephemeral_id = getattr(message, "ephemeral_message_id", None)
    try:
        if ephemeral_id:
            await client.edit_ephemeral_message_text(
                message.chat.id,
                user.id,
                ephemeral_id,
                rich_message=rich,
            )
        else:
            await query.edit_message_text(rich_message=rich)
    except Exception as e:
        logger.warning(f"qsettings rich edit failed: {e.__class__.__name__}: {e}")


async def _qset_render(
    client: PyrogramClient,
    query: pyrogram.types.CallbackQuery,
    view: QuoteSettingsView,
    lang: str,
    mode: str,
    *,
    cat: str | None = None,
):
    if _qset_is_rich(query.message):
        if mode == "main":
            await _qset_edit_rich(client, query, view, lang)
        elif mode == "cat":
            await _qset_edit_rich(client, query, view, lang, open_cat=cat)
        elif mode == "color":
            await _qset_edit_rich(client, query, view, lang, picker="color")
        elif mode == "suffix":
            await _qset_edit_rich(client, query, view, lang, picker="suffix")
        elif mode == "lang":
            await _qset_edit_rich(client, query, view, lang, picker="lang")
        return
    if mode == "main":
        await _qset_edit(
            client,
            query,
            _tr(lang, "bot.msg.quote.qs-title"),
            _qset_main_keyboard(view, lang),
        )
    elif mode == "cat" and cat is not None:
        await _qset_edit(
            client,
            query,
            _tr(lang, f"bot.msg.quote.qs-cat-{cat}-desc"),
            _qset_category_keyboard(cat, view, lang),
        )
    elif mode == "color":
        await _qset_edit(
            client,
            query,
            _tr(lang, "bot.msg.quote.qs-color-title"),
            _qset_color_keyboard(lang),
        )
    elif mode == "suffix":
        await _qset_edit(
            client,
            query,
            _tr(lang, "bot.msg.quote.qs-suffix-title"),
            _qset_suffix_keyboard(lang),
        )
    elif mode == "lang":
        await _qset_edit(
            client,
            query,
            _tr(lang, "bot.msg.quote.qs-title"),
            _qset_language_keyboard(lang),
        )


async def _qset_is_admin(client: PyrogramClient, message, user) -> bool:
    if message.chat is None:
        return False
    if not _is_group(message.chat):
        return True
    try:
        return await common.can_user_manage_bot_in_chat(user, message.chat)
    except Exception:
        return False


@PyrogramClient.on_message(filters.command("qsettings"), group=0)
async def quote_settings_cmd(client: PyrogramClient, message: pyrogram.types.Message):
    chat = message.chat
    user = message.sender_chat or message.from_user
    if not chat or not chat.id or not user:
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    group = _is_group(chat)
    if group and not await _qset_is_admin(client, message, user):
        text, entities = _html_to_entities(
            _tr(lang, "bot.msg.no_permission_group")
        )
        await _send_private_panel(client, message, text, entities=entities)
        return
    view = _resolve_settings_view(chat_config, user_config, group)
    ephemeral_id = getattr(message, "ephemeral_message_id", None)
    if group and ephemeral_id:
        try:
            rich_html = _build_rich_menu(view, lang)
            sent = await client.send_rich_message(
                chat.id,
                rich_message=pyrogram.types.InputRichMessage(html=rich_html),
                ephemeral_message_parameters=pyrogram.types.EphemeralMessageParameters(
                    receiver_user_id=user.id
                ),
                reply_parameters=pyrogram.types.ReplyParameters(
                    ephemeral_message_id=ephemeral_id
                ),
            )
            if sent:
                return
        except Exception as e:
            logger.warning(
                f"qsettings rich send failed: {e.__class__.__name__}: {e}"
            )
    text, entities = _html_to_entities(_tr(lang, "bot.msg.quote.qs-title"))
    await _send_private_panel(
        client,
        message,
        text,
        entities=entities,
        reply_markup=_qset_main_keyboard(view, lang),
    )


@PyrogramClient.on_callback_query(filters.regex(r"^qset:"), group=0)
async def quote_settings_callback(
    client: PyrogramClient, query: pyrogram.types.CallbackQuery
):
    message = query.message
    user = query.from_user
    if message is None or message.chat is None or user is None:
        await query.answer()
        return
    chat = message.chat
    group = _is_group(chat)
    if not await _qset_is_admin(client, message, user):
        await query.answer(
            _tr("zh-CN", "bot.msg.no_permission_group"), show_alert=True
        )
        return
    chat_config = await database.get_chat_config(chat)
    user_config = await database.get_user_config(user)
    lang = _lang_of(chat_config, user_config)
    view = _resolve_settings_view(chat_config, user_config, group)
    parts = str(query.data).split(":")
    action = parts[1] if len(parts) > 1 else ""
    if action == "open":
        await _qset_render(client, query, view, lang, "main")
    elif action == "cat" and len(parts) > 2:
        cat = parts[2]
        if cat == "group" and not group:
            cat = "appearance"
        await _qset_render(client, query, view, lang, "cat", cat=cat)
    elif action == "cycle" and len(parts) > 2:
        key = parts[2]
        cats = {
            "format": "appearance",
            "style": "appearance",
            "backdrop": "appearance",
            "brand": "appearance",
            "partial": "content",
            "gab": "group",
        }
        if key == "format":
            await _save_quote_settings(
                chat, user, group, "format", _qset_cycle(QSET_FORMATS, view.format)
            )
        elif key == "style":
            await _save_quote_settings(
                chat, user, group, "style", _qset_cycle(QSET_STYLES, view.style)
            )
        elif key == "backdrop":
            await _save_quote_settings(
                chat,
                user,
                group,
                "backdrop",
                _qset_cycle(QSET_BACKDROPS, view.backdrop),
            )
        elif key == "brand":
            await _save_quote_settings(
                chat, user, group, "emoji_brand", _qset_cycle(QSET_BRANDS, view.brand)
            )
        elif key == "partial":
            await _save_quote_settings(
                chat,
                user,
                group,
                "partial_mode",
                _qset_cycle(QSET_PARTIAL_MODES, view.partial_mode),
            )
        elif key == "gab" and group:
            value = _qset_cycle(QSET_GAB_PRESETS, view.gab)
            config = await database.get_chat_config(chat)
            config.random_quote_gab = value
            config.quote_probability = (1.0 / value) if value > 0 else 0
            await database.update_chat_config(chat, config)
        chat_config = await database.get_chat_config(chat)
        user_config = await database.get_user_config(user)
        view = _resolve_settings_view(chat_config, user_config, group)
        cat = cats.get(key, "appearance")
        await _qset_render(client, query, view, lang, "cat", cat=cat)
    elif action == "toggle" and len(parts) > 2:
        key = parts[2]
        cats = {
            "media": "content",
            "reply": "content",
            "crop": "content",
            "sendertag": "content",
            "privacy": "privacy",
            "hidden": "privacy",
            "rate": "group",
            "archive": "group",
        }
        if key == "media":
            await _save_quote_settings(
                chat, user, group, "media", not view.media
            )
        elif key == "reply":
            await _save_quote_settings(
                chat, user, group, "show_reply", not view.show_reply
            )
        elif key == "crop":
            await _save_quote_settings(chat, user, group, "crop", not view.crop)
        elif key == "sendertag":
            await _save_quote_settings(
                chat, user, group, "sender_tag", not view.sender_tag
            )
        elif key == "privacy":
            if group:
                await _save_quote_settings(
                    chat, user, True, "privacy", not view.privacy, section="chat"
                )
            else:
                await _save_quote_settings(
                    chat, user, False, "privacy", not view.privacy, section="user"
                )
        elif key == "hidden":
            if group:
                await _save_quote_settings(
                    chat, user, True, "hidden", not view.hidden, section="chat"
                )
            else:
                await _save_quote_settings(
                    chat, user, False, "hidden", not view.hidden, section="user"
                )
        elif key == "rate" and group:
            await _save_quote_settings(
                chat, user, True, "rate", not view.rate, section="chat"
            )
        elif key == "archive" and group:
            await _save_quote_settings(
                chat,
                user,
                True,
                "archive_store_text",
                not view.archive,
                section="chat",
            )
        chat_config = await database.get_chat_config(chat)
        user_config = await database.get_user_config(user)
        view = _resolve_settings_view(chat_config, user_config, group)
        cat = cats.get(key, "appearance")
        if cat == "group" and not group:
            cat = "appearance"
        await _qset_render(client, query, view, lang, "cat", cat=cat)
    elif action == "color":
        if len(parts) > 2 and parts[2] == "set" and len(parts) > 3:
            try:
                value = COLOR_PRESETS[int(parts[3])][1]
            except (ValueError, IndexError):
                value = None
            if value is not None:
                await _save_quote_settings(
                    chat, user, group, "background_color", value
                )
                chat_config = await database.get_chat_config(chat)
                user_config = await database.get_user_config(user)
                view = _resolve_settings_view(chat_config, user_config, group)
            await _qset_render(client, query, view, lang, "cat", cat="appearance")
        else:
            await _qset_render(client, query, view, lang, "color")
    elif action == "suffix":
        if len(parts) > 2 and parts[2] == "set" and len(parts) > 3:
            try:
                value = QSET_SUFFIX_PRESETS[int(parts[3])]
            except (ValueError, IndexError):
                value = None
            if value is not None:
                await _save_quote_settings(
                    chat, user, group, "emoji_suffix", value
                )
                chat_config = await database.get_chat_config(chat)
                user_config = await database.get_user_config(user)
                view = _resolve_settings_view(chat_config, user_config, group)
            await _qset_render(client, query, view, lang, "cat", cat="appearance")
        else:
            await _qset_render(client, query, view, lang, "suffix")
    elif action == "lang":
        if len(parts) > 2:
            code = parts[2]
            if code in i18n.get_available_locales():
                if group:
                    config = await database.get_chat_config(chat)
                    config.lang = code
                    await database.update_chat_config(chat, config)
                else:
                    config = await database.get_user_config(user)
                    config.lang = code
                    await database.update_user_config(user.id, config)
                lang = code
                chat_config = await database.get_chat_config(chat)
                user_config = await database.get_user_config(user)
                view = _resolve_settings_view(chat_config, user_config, group)
            await _qset_render(client, query, view, lang, "main")
            await query.answer(code)
            return
        await _qset_render(client, query, view, lang, "lang")
        await query.answer()
        return
    elif action == "reset":
        if group:
            config = await database.get_chat_config(chat)
            config.quote = type(config.quote)()
            config.privacy = False
            config.hidden = True
            config.rate = True
            config.random_quote_gab = 800
            config.archive_store_text = True
            config.quote_probability = 1.0 / 800
            await database.update_chat_config(chat, config)
        else:
            config = await database.get_user_config(user)
            config.quote = type(config.quote)()
            config.privacy = False
            config.hidden = True
            await database.update_user_config(user.id, config)
        chat_config = await database.get_chat_config(chat)
        user_config = await database.get_user_config(user)
        view = _resolve_settings_view(chat_config, user_config, group)
        await _qset_render(client, query, view, lang, "main")
        await query.answer(_tr(lang, "bot.msg.quote.qs-reset-done"))
        return
    await query.answer()
