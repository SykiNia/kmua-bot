"""Source-message selection for `/q`, ported from quote-bot's select.ts."""

from __future__ import annotations

import copy
from typing import Any

import pyrogram

from kmua.common.utils import is_explicit_reply

from .entities import quote_selection
from .media import has_any_media

MAX_MESSAGES = 50
MAX_FETCH_IDS = 50
ALBUM_WINDOW = 9


def is_topic_root(reply: Any) -> bool:
    return reply is not None and getattr(reply, "forum_topic_created", None) is not None


def _same_topic(anchor: Any, message: Any) -> bool:
    anchor_topic = bool(getattr(anchor, "topic_message", False))
    msg_topic = bool(getattr(message, "topic_message", False))
    if not anchor_topic:
        return not msg_topic
    return msg_topic and getattr(message, "message_thread_id", None) == getattr(
        anchor, "message_thread_id", None
    )


def _has_special_content(m: Any) -> bool:
    return bool(
        getattr(m, "poll", None)
        or getattr(m, "dice", None)
        or getattr(m, "venue", None)
        or getattr(m, "location", None)
        or getattr(m, "contact", None)
        or getattr(m, "checklist", None)
        or getattr(m, "gift", None)
        or getattr(m, "giveaway", None)
        or getattr(m, "giveaway_winners", None)
        or getattr(m, "giveaway_completed", None)
        or getattr(m, "story", None)
        or getattr(m, "pinned_message", None)
        or getattr(m, "new_chat_members", None)
        or getattr(m, "left_chat_member", None)
        or getattr(m, "new_chat_title", None)
        or getattr(m, "new_chat_photo", None)
        or getattr(m, "delete_chat_photo", None)
        or getattr(m, "group_chat_created", None)
        or getattr(m, "supergroup_chat_created", None)
        or getattr(m, "channel_chat_created", None)
        or getattr(m, "video_chat_started", None)
        or getattr(m, "video_chat_ended", None)
        or getattr(m, "video_chat_scheduled", None)
        or getattr(m, "video_chat_members_invited", None)
        or getattr(m, "forum_topic_edited", None)
        or getattr(m, "forum_topic_closed", None)
        or getattr(m, "forum_topic_reopened", None)
        or getattr(m, "general_forum_topic_hidden", None)
        or getattr(m, "general_forum_topic_unhidden", None)
        or getattr(m, "message_auto_delete_timer_changed", None)
    )


def has_content(message: Any) -> bool:
    if message is None or getattr(message, "empty", False):
        return False
    return bool(
        getattr(message, "text", None)
        or getattr(message, "caption", None)
        or has_any_media(message)
        or _has_special_content(message)
        or getattr(message, "rich_message", None)
    )


def _is_tile(message: Any) -> bool:
    return bool(
        getattr(message, "photo", None)
        or getattr(message, "video", None)
        or getattr(message, "animation", None)
    )


def _clone(message: Any) -> Any:
    try:
        return copy.copy(message)
    except Exception:
        return message


async def _fetch_messages(
    client: pyrogram.Client, chat_id: int, ids: list[int]
) -> list[pyrogram.types.Message]:
    if not ids:
        return []
    try:
        result = await client.get_messages(chat_id=chat_id, message_ids=ids)
    except Exception:
        return []
    if result is None:
        return []
    if isinstance(result, pyrogram.types.Message):
        return [result]
    return [m for m in result if m is not None and not getattr(m, "empty", False)]


async def expand_albums(
    messages: list[pyrogram.types.Message], client: pyrogram.Client, chat_id: int
) -> list[pyrogram.types.Message]:
    groups: set[int] = set()
    for message in messages:
        gid = getattr(message, "media_group_id", None)
        if gid is not None and _is_tile(message):
            groups.add(gid)
    if not groups:
        return messages

    have = {getattr(m, "id", 0) for m in messages}
    extra: dict[int, list[pyrogram.types.Message]] = {}
    for gid in groups:
        anchor = next(
            (getattr(m, "id") for m in messages if getattr(m, "media_group_id", None) == gid),
            None,
        )
        if anchor is None:
            continue
        ids = [
            mid
            for mid in range(anchor - ALBUM_WINDOW, anchor + ALBUM_WINDOW + 1)
            if mid > 0 and mid not in have
        ]
        fetched = await _fetch_messages(client, chat_id, ids)
        extra[gid] = [
            m
            for m in fetched
            if getattr(m, "media_group_id", None) == gid and _is_tile(m)
        ]

    out: list[pyrogram.types.Message] = []
    placed: set[int] = set()
    for message in messages:
        gid = getattr(message, "media_group_id", None)
        if gid is None or not _is_tile(message) or gid not in extra:
            out.append(message)
            continue
        if gid in placed:
            continue
        placed.add(gid)
        natives = [m for m in messages if getattr(m, "media_group_id", None) == gid]
        all_members = [*natives, *extra[gid]]
        all_members.sort(key=lambda m: getattr(m, "id", 0))
        out.extend(all_members[: ALBUM_MAX + len(natives)])
    return out


ALBUM_MAX = 10


def clamp_count(raw: int | None) -> tuple[int, bool]:
    count = raw if raw is not None else 1
    backwards = count < 0
    count = min(max(abs(count), 1), MAX_MESSAGES)
    return count, backwards


async def select_source_messages(
    client: pyrogram.Client,
    trigger: pyrogram.types.Message,
    chat_id: int,
    is_private: bool,
    count: int | None,
    need_reply: bool,
) -> list[pyrogram.types.Message]:
    """Decide and fetch the source messages a `/q` covers."""
    reply = trigger.reply_to_message
    if reply is not None and (is_topic_root(reply) or not is_explicit_reply(trigger)):
        reply = None

    selection = quote_selection(getattr(trigger, "quote", None)) if reply else None

    first_message: pyrogram.types.Message | None = None
    if reply is not None and getattr(reply, "id", None):
        first_message = reply
    elif is_private:
        first_message = trigger
    if first_message is None:
        return []

    first_id = getattr(first_message, "id", None)
    if not first_id:
        return []

    wanted_count, backwards = clamp_count(count)

    if wanted_count == 1:
        source = _clone(first_message)
        if selection:
            source.selection = selection
        if need_reply and getattr(source, "reply_to_message", None) is None:
            fetched = await _fetch_messages(client, chat_id, [first_id])
            if fetched and getattr(fetched[0], "reply_to_message", None) is not None:
                source.reply_to_message = fetched[0].reply_to_message
        if getattr(source, "media_group_id", None) is not None:
            expanded = await expand_albums([source], client, chat_id)
            if expanded:
                return expanded
        return [source]

    span = min(wanted_count * 2, MAX_FETCH_IDS)
    start_id = first_id - (span - 1) if backwards else first_id
    ids = [start_id + i for i in range(span)]
    range_messages = await _fetch_messages(client, chat_id, ids)

    # `/q 2` 这类命令本身也会占用一个 message_id。它不能进入引用内容，
    # 否则回复消息 + `/q 2` 会变成引用命令文本。
    trigger_id = getattr(trigger, "id", None)
    by_id: dict[int, pyrogram.types.Message] = {}
    for fetched_message in range_messages:
        message_id = getattr(fetched_message, "id", None)
        if message_id:
            by_id[message_id] = fetched_message
    if trigger_id and trigger_id != first_id:
        by_id.pop(trigger_id, None)

    # Telegram 的 get_messages 可能不返回被回复的那条原始消息（例如机器人
    # 入群前的消息），但 update 里的 reply_to_message 本身就在。始终把
    # 被回复消息补回来，保证计数从它开始。
    anchor = by_id.get(first_id)
    if anchor is None:
        anchor = _clone(first_message)
        if getattr(anchor, "reply_to_message", None) is None and getattr(
            first_message, "reply_to_message", None
        ) is not None:
            anchor.reply_to_message = first_message.reply_to_message
    by_id[first_id] = anchor

    ordered = sorted(by_id.values(), key=lambda m: getattr(m, "id", 0))
    fetched = [m for m in ordered if has_content(m) and _same_topic(anchor, m)]
    picked = fetched[-wanted_count:] if backwards else fetched[:wanted_count]
    if not picked:
        picked = [anchor]
    messages = await expand_albums(picked, client, chat_id)

    if selection:
        for index, message in enumerate(messages):
            if getattr(message, "id", None) == first_id:
                cloned = _clone(message)
                cloned.selection = selection
                messages[index] = cloned
                break
    return messages
