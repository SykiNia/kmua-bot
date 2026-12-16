"""Quote payload assembly ported from quote-bot's assemble/build-message."""

from __future__ import annotations

import asyncio
import copy
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import pyrogram
from pyrogram import enums

from kmua import database, i18n
from .entities import entities_to_list, quote_selection
from .media import album_item, extract_media
from .sender import (
    Sender,
    compose_name,
    is_synthetic_id,
    resolve_message_origin,
    resolve_sender_colors,
    resolve_sender_photo,
    sender_from_chat,
    sender_from_user,
    stub_from_name,
    synthetic_id,
)


def _t(lang: str, key: str, **kwargs) -> str:
    value = i18n.t(key, locale=lang)
    if kwargs:
        try:
            return value.format(**kwargs)
        except Exception:
            return value
    return value


def _msg_id(message: Any) -> int | None:
    return getattr(message, "id", None)


def _msg_text(message: Any) -> str | None:
    value = getattr(message, "text", None)
    return str(value) if value else None


def _msg_caption(message: Any) -> str | None:
    value = getattr(message, "caption", None)
    return str(value) if value else None


def _msg_entities(message: Any) -> list | None:
    return getattr(message, "entities", None) or getattr(message, "caption_entities", None)


def _sender_name(sender: Sender | None) -> str:
    if sender is None:
        return ""
    return compose_name(sender) or ""


def _is_forwarded(message: Any) -> bool:
    if getattr(message, "automatic_forward", None):
        return False
    return getattr(message, "forward_origin", None) is not None


def _origin_author_id(message: Any) -> int | None:
    origin = getattr(message, "forward_origin", None)
    if origin is not None:
        if getattr(origin, "type", None) == enums.MessageOriginType.USER:
            user = getattr(origin, "sender_user", None)
            return getattr(user, "id", None) if user else None
    return None


def _is_channel_forward(message: Any) -> bool:
    origin = getattr(message, "forward_origin", None)
    return getattr(origin, "type", None) in (
        enums.MessageOriginType.CHANNEL,
        enums.MessageOriginType.CHAT,
    )


# Hidden-sender lookup queries UserData.full_name and only accepts an
# unambiguous hit, matching quote-bot's archive enrichment.
async def enrich_hidden_sender(name: str) -> Sender | None:
    try:
        import sqlalchemy

        from kmua.database.models import UserData

        async with database.get_session() as session:
            rows = (
                await session.execute(
                    sqlalchemy.select(UserData)
                    .where(UserData.full_name == name)
                    .limit(2)
                )
            ).scalars().all()
        if len(rows) != 1:
            return None
        row = rows[0]
        parts = (row.full_name or "").split(" ", 1)
        return Sender(
            id=row.id,
            first_name=parts[0] if parts else None,
            last_name=parts[1] if len(parts) > 1 else None,
            username=row.username,
            name=row.full_name,
        )
    except Exception:
        return None


def _build_forward(message: Any, lang: str) -> dict | None:
    name = ""
    from_info: dict | None = None
    origin = getattr(message, "forward_origin", None)
    if origin is not None:
        origin_type = getattr(origin, "type", None)
        if origin_type == enums.MessageOriginType.USER:
            user = getattr(origin, "sender_user", None)
            if user is not None:
                first = getattr(user, "first_name", None) or ""
                last = getattr(user, "last_name", None) or ""
                name = " ".join(x for x in (first, last) if x).strip()
                from_info = {
                    "id": user.id,
                    "username": getattr(user, "username", None),
                    "kind": "user",
                }
        elif origin_type == enums.MessageOriginType.HIDDEN_USER:
            name = getattr(origin, "sender_user_name", "") or ""
            from_info = {"kind": "hidden"}
        elif origin_type in (
            enums.MessageOriginType.CHAT,
            enums.MessageOriginType.CHANNEL,
        ):
            chat = (
                getattr(origin, "chat", None)
                if origin_type == enums.MessageOriginType.CHANNEL
                else getattr(origin, "sender_chat", None)
            )
            if chat is not None:
                name = getattr(chat, "title", None) or ""
                from_info = {
                    "id": chat.id,
                    "username": getattr(chat, "username", None),
                    "kind": "chat",
                }
    if from_info is None:
        return None
    label = (
        _t(lang, "bot.msg.quote.forwarded_from", name=name)
        if name
        else _t(lang, "bot.msg.quote.forwarded_message")
    )
    return {"label": label, "name": name or None, "from": from_info}


def _forward_origin_sender(message: Any) -> Sender | None:
    return resolve_message_origin(getattr(message, "forward_origin", None))


async def _resolve_sender(message: Any, lang: str, hidden: bool) -> Sender:
    story = getattr(message, "story", None)
    if story is not None and getattr(story, "chat", None) is not None:
        return sender_from_chat(story.chat) or Sender()
    origin = getattr(message, "forward_origin", None)
    if (
        hidden
        and origin is not None
        and getattr(origin, "type", None) == enums.MessageOriginType.HIDDEN_USER
    ):
        name = getattr(origin, "sender_user_name", "") or ""
        enriched = await enrich_hidden_sender(name)
        if enriched is not None:
            return enriched
        return stub_from_name(name)
    origin_sender = _forward_origin_sender(message)
    if origin_sender is not None:
        return origin_sender
    sender_chat = getattr(message, "sender_chat", None)
    if sender_chat is not None:
        sender = sender_from_chat(sender_chat)
        if sender is not None:
            return sender
    from_user = getattr(message, "from_user", None)
    if from_user is not None:
        sender = sender_from_user(from_user)
        if sender is not None:
            if getattr(message, "sender_tag", None):
                sender.author_signature = message.sender_tag
            return sender
    return Sender()


async def _resolve_reply_sender(reply: Any, hidden: bool) -> Sender | None:
    if reply is None:
        return None
    origin = getattr(reply, "forward_origin", None)
    if (
        hidden
        and origin is not None
        and getattr(origin, "type", None) == enums.MessageOriginType.HIDDEN_USER
    ):
        name = getattr(origin, "sender_user_name", "") or ""
        enriched = await enrich_hidden_sender(name)
        if enriched is not None:
            return enriched
        return stub_from_name(name)
    sender = _forward_origin_sender(reply)
    if sender is not None:
        return sender
    sender_chat = getattr(reply, "sender_chat", None)
    if sender_chat is not None:
        return sender_from_chat(sender_chat)
    from_user = getattr(reply, "from_user", None)
    if from_user is not None:
        return sender_from_user(from_user)
    return None


def _reply_media_kind(reply: Any) -> dict | None:
    photo = getattr(reply, "photo", None)
    if photo is not None:
        return {"kind": "photo", "fileId": getattr(photo, "file_id", None)}
    sticker = getattr(reply, "sticker", None)
    if sticker is not None:
        thumb = (getattr(sticker, "thumbs", None) or [None])[0]
        return {"kind": "sticker", "fileId": getattr(thumb, "file_id", None)}
    animation = getattr(reply, "animation", None)
    if animation is not None:
        thumbs = getattr(animation, "thumbs", None) or []
        return {"kind": "animation", "fileId": getattr(thumbs[-1], "file_id", None) if thumbs else None}
    video = getattr(reply, "video", None)
    if video is not None:
        thumbs = getattr(video, "thumbs", None) or []
        return {"kind": "video", "fileId": getattr(thumbs[-1], "file_id", None) if thumbs else None}
    video_note = getattr(reply, "video_note", None)
    if video_note is not None:
        thumbs = getattr(video_note, "thumbs", None) or []
        return {"kind": "video_note", "fileId": getattr(thumbs[-1], "file_id", None) if thumbs else None}
    voice = getattr(reply, "voice", None)
    if voice is not None:
        return {"kind": "voice", "duration": getattr(voice, "duration", None)}
    audio = getattr(reply, "audio", None)
    if audio is not None:
        return {"kind": "audio", "duration": getattr(audio, "duration", None)}
    document = getattr(reply, "document", None)
    if document is not None:
        thumbs = getattr(document, "thumbs", None) or []
        return {
            "kind": "document",
            "fileId": getattr(thumbs[-1], "file_id", None) if thumbs else None,
        }
    story = getattr(reply, "story", None)
    if story is not None:
        return {"kind": "story"}
    return None


def _reply_label(reply: Any, lang: str) -> str | None:
    if getattr(reply, "photo", None) is not None:
        return _t(lang, "bot.msg.quote.kind_photo")
    if getattr(reply, "sticker", None) is not None:
        return _t(lang, "bot.msg.quote.kind_sticker")
    if getattr(reply, "animation", None) is not None:
        return _t(lang, "bot.msg.quote.kind_gif")
    if getattr(reply, "video", None) is not None:
        return _t(lang, "bot.msg.quote.kind_video")
    if getattr(reply, "video_note", None) is not None:
        return _t(lang, "bot.msg.quote.kind_video_note")
    if getattr(reply, "voice", None) is not None:
        return _t(lang, "bot.msg.quote.kind_voice")
    if getattr(reply, "audio", None) is not None:
        return _t(lang, "bot.msg.quote.kind_audio")
    document = getattr(reply, "document", None)
    if document is not None:
        return getattr(document, "file_name", None) or _t(
            lang, "bot.msg.quote.kind_document"
        )
    poll = getattr(reply, "poll", None)
    if poll is not None:
        return f"📊 {getattr(poll, 'question', None) or _t(lang, 'bot.msg.quote.kind_poll')}"
    dice = getattr(reply, "dice", None)
    if dice is not None and getattr(dice, "emoji", None):
        return dice.emoji
    special = _special_text(reply, lang)
    if special:
        return special.split("\n")[0]
    if getattr(reply, "story", None) is not None:
        return _t(lang, "bot.msg.quote.kind_story")
    media = getattr(reply, "media", None)
    media_name = getattr(media, "name", None)
    if media_name:
        mapping = {
            "PHOTO": "kind_photo",
            "STICKER": "kind_sticker",
            "VIDEO": "kind_video",
            "ANIMATION": "kind_gif",
            "VIDEO_NOTE": "kind_video_note",
            "VOICE": "kind_voice",
            "AUDIO": "kind_audio",
            "DOCUMENT": "kind_document",
            "POLL": "kind_poll",
            "LOCATION": "kind_location",
            "VENUE": "kind_location",
            "CONTACT": "kind_contact",
            "STORY": "kind_story",
            "PAID_MEDIA": "kind_photo",
        }
        key = mapping.get(media_name.upper())
        if key:
            return _t(lang, f"bot.msg.quote.{key}")
    return _t(lang, "bot.msg.quote.reply_unknown")


def _build_reply_message(
    reply: Any,
    reply_sender: Sender | None,
    quote: Any,
    lang: str,
) -> dict:
    out: dict = {}
    name = compose_name(reply_sender) if reply_sender else None
    if name:
        out["name"] = name
    if reply_sender is not None:
        out["chatId"] = reply_sender.id or synthetic_id(name or "")
        if reply_sender.accent_color_id is not None:
            out["accentColorId"] = reply_sender.accent_color_id
        if reply_sender.background_emoji_id:
            out["backgroundEmojiId"] = reply_sender.background_emoji_id
    selection = quote_selection(quote)
    own_text = (
        (selection or {}).get("text")
        or _msg_text(reply)
        or _msg_caption(reply)
        or None
    )
    out["text"] = (
        own_text
        or _reply_label(reply, lang)
        or _t(lang, "bot.msg.quote.reply_unknown")
    )
    if selection and selection.get("entities"):
        out["entities"] = selection["entities"]
    elif own_text:
        entities = entities_to_list(_msg_entities(reply))
        if entities:
            out["entities"] = entities
    media = _reply_media_kind(reply)
    if media:
        out["media"] = media
    return out


def _special_text(message: Any, lang: str) -> str | None:
    dice = getattr(message, "dice", None)
    if dice is not None and getattr(dice, "emoji", None):
        return dice.emoji
    poll = getattr(message, "poll", None)
    if poll is not None:
        question = getattr(poll, "question", "") or ""
        options = getattr(poll, "options", None) or []
        lines = [f"📊 {question}"]
        for opt in options[:6]:
            lines.append(f"• {getattr(opt, 'text', '')}")
        if len(options) > 6:
            lines.append("…")
        return "\n".join(lines)
    venue = getattr(message, "venue", None)
    if venue is not None:
        title = getattr(venue, "title", None) or _t(lang, "bot.msg.quote.kind_location")
        address = getattr(venue, "address", None)
        return "\n".join(x for x in (f"📍 {title}", address) if x)
    location = getattr(message, "location", None)
    if location is not None:
        return f"📍 {_t(lang, 'bot.msg.quote.kind_location')}"
    contact = getattr(message, "contact", None)
    if contact is not None:
        name = " ".join(
            x
            for x in (
                getattr(contact, "first_name", None),
                getattr(contact, "last_name", None),
            )
            if x
        )
        return f"👤 {name or _t(lang, 'bot.msg.quote.kind_contact')}"
    return None


def _service_line(message: Any, lang: str) -> str | None:
    new_members = getattr(message, "new_chat_members", None)
    if new_members:
        names = ", ".join(
            " ".join(
                x
                for x in (
                    getattr(u, "first_name", None),
                    getattr(u, "last_name", None),
                )
                if x
            )
            or getattr(u, "username", None)
            or ""
            for u in new_members[:3]
        )
        sender = getattr(message, "from_user", None)
        self_join = (
            len(new_members) == 1
            and sender is not None
            and getattr(new_members[0], "id", None) == getattr(sender, "id", None)
        )
        if self_join or not names:
            return "👋 " + _t(lang, "bot.msg.quote.service_joined")
        return "➕ " + _t(lang, "bot.msg.quote.service_added", names=names)
    left = getattr(message, "left_chat_member", None)
    if left is not None:
        name = " ".join(
            x for x in (getattr(left, "first_name", None), getattr(left, "last_name", None)) if x
        ) or getattr(left, "username", None) or ""
        return "🚪 " + (
            _t(lang, "bot.msg.quote.service_removed", name=name)
            if name
            else _t(lang, "bot.msg.quote.service_left")
        )
    title = getattr(message, "new_chat_title", None)
    if title:
        return "✏️ " + _t(lang, "bot.msg.quote.service_title", title=title[:64])
    if getattr(message, "new_chat_photo", None):
        return "🖼 " + _t(lang, "bot.msg.quote.service_photo")
    if getattr(message, "delete_chat_photo", None):
        return "🗑 " + _t(lang, "bot.msg.quote.service_photo_removed")
    if getattr(message, "group_chat_created", None) or getattr(
        message, "supergroup_chat_created", None
    ):
        return "👥 " + _t(lang, "bot.msg.quote.service_group_created")
    if getattr(message, "channel_chat_created", None):
        return "📢 " + _t(lang, "bot.msg.quote.service_channel_created")
    pinned = getattr(message, "pinned_message", None)
    if pinned is not None:
        excerpt = (
            (_msg_text(pinned) or _msg_caption(pinned) or "").strip().replace("\n", " ")
        )
        if len(excerpt) > 40:
            excerpt = excerpt[:39].rstrip() + "…"
        if excerpt:
            return "📌 " + _t(lang, "bot.msg.quote.service_pinned_text", text=excerpt)
        return "📌 " + _t(lang, "bot.msg.quote.service_pinned")
    if getattr(message, "video_chat_started", None):
        return "📹 " + _t(lang, "bot.msg.quote.service_video_started")
    if getattr(message, "video_chat_ended", None):
        return "📹 " + _t(lang, "bot.msg.quote.service_video_ended")
    if getattr(message, "video_chat_scheduled", None):
        return "📹 " + _t(lang, "bot.msg.quote.service_video_scheduled_soon")
    if getattr(message, "forum_topic_closed", None):
        return "🔒 " + _t(lang, "bot.msg.quote.service_topic_closed")
    if getattr(message, "forum_topic_reopened", None):
        return "🔓 " + _t(lang, "bot.msg.quote.service_topic_reopened")
    if getattr(message, "general_forum_topic_hidden", None):
        return "🙈 " + _t(lang, "bot.msg.quote.service_general_hidden")
    if getattr(message, "general_forum_topic_unhidden", None):
        return "👁 " + _t(lang, "bot.msg.quote.service_general_unhidden")
    edited = getattr(message, "forum_topic_edited", None)
    if edited is not None:
        name = getattr(edited, "name", None)
        if name:
            return "✏️ " + _t(lang, "bot.msg.quote.service_topic_renamed", name=name[:64])
        return "✏️ " + _t(lang, "bot.msg.quote.service_topic_icon")
    return None


def _apply_checklist(out: dict, message: Any, lang: str) -> bool:
    checklist = getattr(message, "checklist", None)
    if checklist is None:
        return False
    tasks = []
    for task in (getattr(checklist, "tasks", None) or [])[:30]:
        task_out: dict = {
            "text": getattr(task, "text", "") or "",
            "done": bool(
                getattr(task, "completed_by", None)
                or getattr(task, "completion_date", None)
            ),
        }
        entities = entities_to_list(getattr(task, "entities", None))
        if entities:
            task_out["entities"] = entities
        tasks.append(task_out)
    done = sum(1 for t in tasks if t["done"])
    payload: dict = {
        "title": getattr(checklist, "title", None)
        or _t(lang, "bot.msg.quote.checklist"),
        "tasks": tasks,
    }
    if tasks:
        payload["footer"] = _t(
            lang, "bot.msg.quote.checklist_progress", done=done, total=len(tasks)
        )
    out["checklist"] = payload
    text = payload["title"] + "".join(
        f"\n{'☑' if t['done'] else '☐'} {t['text']}" for t in tasks
    )
    out["text"] = text
    out.pop("entities", None)
    return True


@dataclass
class AssembleDeps:
    client: pyrogram.Client
    chat_id: int
    chat_type: str
    lang: str
    hidden: bool = True
    crop: bool = False
    force_media: bool = False
    text_only: bool = False
    show_reply: bool = False
    quote_mode: str = "framed"
    show_sender_tag: bool = True
    show_topic: bool = False
    group_privacy: bool = False
    is_group: bool = False
    _role_cache: dict[int, str | None] = field(default_factory=dict)
    _tag_cache: dict[int, str | None] = field(default_factory=dict)
    _privacy_cache: dict[int, bool] = field(default_factory=dict)

    async def is_user_private(self, user_id: int | None) -> bool:
        if not user_id or user_id <= 0 or is_synthetic_id(user_id):
            return False
        if user_id in self._privacy_cache:
            return self._privacy_cache[user_id]
        try:
            config = await database.get_user_config(user_id)
            value = bool(config.privacy)
        except Exception:
            value = False
        self._privacy_cache[user_id] = value
        return value

    async def is_group_member(self, user_id: int | None) -> bool:
        if not user_id or not self.is_group:
            return False
        try:
            return (await database.get_association(user_id, self.chat_id)) is not None
        except Exception:
            return False

    async def get_author_tag(self, user_id: int | None) -> str | None:
        if not user_id or not self.is_group:
            return None
        if user_id in self._tag_cache:
            return self._tag_cache[user_id]
        tag: str | None = None
        try:
            member = await asyncio.wait_for(
                self.client.get_chat_member(self.chat_id, user_id), timeout=3.0
            )
            if member is not None:
                status = getattr(member, "status", None)
                if status in (
                    enums.ChatMemberStatus.OWNER,
                    enums.ChatMemberStatus.ADMINISTRATOR,
                ):
                    tag = getattr(member, "custom_title", None) or None
                elif status == enums.ChatMemberStatus.MEMBER or getattr(
                    member, "is_member", False
                ):
                    tag = getattr(member, "tag", None) or None
        except Exception:
            tag = None
        if len(self._tag_cache) > 2000:
            self._tag_cache.clear()
        self._tag_cache[user_id] = tag
        return tag

    async def get_author_role(self, user_id: int | None) -> str | None:
        if not user_id or not self.is_group:
            return None
        if user_id in self._role_cache:
            return self._role_cache[user_id]
        role: str | None = None
        try:
            member = await asyncio.wait_for(
                self.client.get_chat_member(self.chat_id, user_id), timeout=3.0
            )
            if member is not None:
                if member.status == enums.ChatMemberStatus.OWNER:
                    role = "owner"
                elif member.status == enums.ChatMemberStatus.ADMINISTRATOR:
                    role = "admin"
        except Exception:
            role = None
        if len(self._role_cache) > 2000:
            self._role_cache.clear()
        self._role_cache[user_id] = role
        return role


async def _sender_with_lookups(sender: Sender, deps: AssembleDeps) -> Sender:
    if sender.id and sender.id > 0:
        private = await deps.is_user_private(sender.id)
        if private:
            return sender
    out = sender.copy()
    if out.photo is None and out.id and out.id != 0 and not is_synthetic_id(out.id):
        photo = await resolve_sender_photo(deps.client, out.id)
        if photo:
            out.photo = photo
    if out.accent_color_id is None and out.id and out.id != 0 and not is_synthetic_id(out.id):
        colors = await resolve_sender_colors(deps.client, out.id)
        if colors:
            if colors.get("accentColorId") is not None:
                out.accent_color_id = colors["accentColorId"]
            if colors.get("backgroundEmojiId"):
                out.background_emoji_id = colors["backgroundEmojiId"]
    return out


def _resolve_topic(message: Any) -> dict | None:
    topic = getattr(message, "topic", None)
    if topic is not None:
        title = getattr(topic, "title", None)
        if title:
            out = {"name": title}
            icon_color = getattr(topic, "icon_color", None)
            if isinstance(icon_color, int) and 0 <= icon_color <= 0xFFFFFF:
                out["iconColor"] = f"#{icon_color:06x}"
            emoji_id = getattr(topic, "icon_emoji_id", None)
            if emoji_id:
                out["iconEmojiId"] = str(emoji_id)
            return out
    reply = getattr(message, "reply_to_message", None)
    created = getattr(reply, "forum_topic_created", None) if reply else None
    if created is not None:
        title = getattr(created, "title", None)
        if title:
            out = {"name": title}
            icon_color = getattr(created, "icon_color", None)
            if isinstance(icon_color, int) and 0 <= icon_color <= 0xFFFFFF:
                out["iconColor"] = f"#{icon_color:06x}"
            emoji_id = getattr(created, "custom_emoji_id", None)
            if emoji_id:
                out["iconEmojiId"] = str(emoji_id)
            return out
    return None


def _merge_albums(messages: list[Any]) -> list[Any]:
    groups: dict[Any, list[Any]] = {}
    for message in messages:
        gid = getattr(message, "media_group_id", None)
        if gid is not None and (
            getattr(message, "photo", None)
            or getattr(message, "video", None)
            or getattr(message, "animation", None)
        ):
            groups.setdefault(gid, []).append(message)
    out: list[Any] = []
    done: set[Any] = set()
    for message in messages:
        gid = getattr(message, "media_group_id", None)
        members = groups.get(gid) if gid is not None else None
        if members is None:
            out.append(message)
            continue
        if gid in done:
            continue
        done.add(gid)
        ordered = sorted(members, key=lambda m: getattr(m, "id", 0))
        items = []
        for part in ordered:
            item = album_item(part)
            if item and len(items) < 10:
                items.append(item)
        if len(items) < 2:
            out.extend(members)
            continue
        base = next(
            (
                part
                for part in ordered
                if _msg_caption(part) or _msg_text(part)
            ),
            ordered[0],
        )
        try:
            merged = copy.copy(base)
            merged.id = getattr(ordered[0], "id", getattr(base, "id", None))
            merged.album = items
            for attr in ("photo", "video", "animation"):
                if hasattr(merged, attr):
                    try:
                        setattr(merged, attr, None)
                    except Exception:
                        pass
            out.append(merged)
        except Exception:
            out.append(base)
    return out


@dataclass
class AssembledQuote:
    messages: list[dict]
    privacy: bool
    private_ids: list[int]


async def assemble_quote_messages(
    sources: list[Any], deps: AssembleDeps
) -> AssembledQuote:
    messages_out: list[dict] = []
    privacy = deps.group_privacy
    private_ids: set[int] = set()
    last_sender_id: int | None = None
    merged = _merge_albums(sources)
    is_private_chat = deps.chat_type == "private"

    for source in merged:
        message_id = _msg_id(source)
        if message_id is None:
            continue

        from_sender = await _resolve_sender(source, deps.lang, deps.hidden)
        from_private = await deps.is_user_private(from_sender.id)
        if from_private:
            privacy = True
        if from_private and from_sender.id and not is_synthetic_id(from_sender.id):
            private_ids.add(from_sender.id)

        forwarded = _is_forwarded(source) and not is_private_chat
        attribute_to_origin = False
        if forwarded:
            if _is_channel_forward(source):
                attribute_to_origin = True
            else:
                origin_id = _origin_author_id(source)
                if origin_id is not None:
                    attribute_to_origin = await deps.is_group_member(origin_id)

        group_forwarder: Sender | None = None
        if forwarded and not attribute_to_origin:
            sender_chat = getattr(source, "sender_chat", None)
            if sender_chat is not None:
                group_forwarder = sender_from_chat(sender_chat)
            else:
                from_user = getattr(source, "from_user", None)
                if from_user is not None:
                    group_forwarder = sender_from_user(from_user)

        effective_sender_id = (
            group_forwarder.id
            if group_forwarder is not None and group_forwarder.id is not None
            else from_sender.id
        )
        is_first_in_streak = (
            last_sender_id is None or effective_sender_id != last_sender_id
        )

        forward = None
        if forwarded and not attribute_to_origin:
            forward = _build_forward(source, deps.lang)
            if group_forwarder is not None:
                display_base = group_forwarder
            else:
                display_base = from_sender
        else:
            display_base = from_sender

        display_private = (
            await deps.is_user_private(display_base.id)
            if group_forwarder is not None
            else from_private
        )
        if display_private:
            privacy = True
            if display_base.id and not is_synthetic_id(display_base.id):
                private_ids.add(display_base.id)
        display_sender = display_base.copy()
        if display_private:
            display_sender.photo = None
            display_sender.emoji_status = None
        else:
            display_sender = await _sender_with_lookups(display_sender, deps)
        if display_private:
            display_sender.photo = False

        author_tag: str | None = None
        author_role: str | None = None
        if deps.show_sender_tag:
            if group_forwarder is None:
                origin = getattr(source, "forward_origin", None)
                if origin is not None and getattr(origin, "type", None) in (
                    enums.MessageOriginType.CHAT,
                    enums.MessageOriginType.CHANNEL,
                ):
                    author_tag = getattr(origin, "author_signature", None)
                else:
                    forwarded_source = origin is not None
                    if forwarded_source:
                        origin_id = _origin_author_id(source)
                        if origin_id is not None and not is_private_chat:
                            author_tag = await deps.get_author_tag(origin_id)
                            author_role = await deps.get_author_role(origin_id)
                    else:
                        author_tag = getattr(source, "sender_tag", None) or getattr(
                            source, "author_signature", None
                        )
                        author_id = from_sender.id
                        if author_id and author_id > 0:
                            author_role = await deps.get_author_role(author_id)
        tag_text = author_tag
        if tag_text is None and author_role:
            tag_text = _t(
                deps.lang,
                "bot.msg.quote.tag_owner"
                if author_role == "owner"
                else "bot.msg.quote.tag_admin",
            )

        reply_sender = None
        reply_source = getattr(source, "reply_to_message", None)
        if reply_source is not None and getattr(reply_source, "forum_topic_created", None):
            reply_source = None
        if deps.show_reply and reply_source is not None:
            reply_sender = await _resolve_reply_sender(reply_source, deps.hidden)
            if reply_sender and await deps.is_user_private(reply_sender.id):
                reply_sender = reply_sender.copy()
                reply_sender.photo = False
                privacy = True
        if reply_sender and reply_sender.id and not is_synthetic_id(reply_sender.id):
            if await deps.is_user_private(reply_sender.id):
                private_ids.add(reply_sender.id)
        if reply_sender is not None and not reply_sender.photo:
            reply_sender = await _sender_with_lookups(reply_sender, deps)

        out: dict = {"avatar": True, "message_id": message_id}
        date = getattr(source, "date", None)
        if isinstance(date, datetime):
            out["date"] = int(date.timestamp())
        elif isinstance(date, int):
            out["date"] = date

        text = _msg_text(source)
        entities = entities_to_list(getattr(source, "entities", None))
        caption = _msg_caption(source)
        if caption:
            text = caption
            entities = entities_to_list(getattr(source, "caption_entities", None))

        selection = (
            getattr(source, "selection", None)
            if deps.quote_mode != "off"
            else None
        )
        if selection:
            text = selection.get("text")
            entities = selection.get("entities")
            if deps.quote_mode == "framed":
                out["isQuote"] = True

        if not text or (deps.force_media and not deps.text_only):
            media = extract_media(
                source, has_text=bool(text), crop=deps.crop
            )
            out.update(media)
            album = getattr(source, "album", None)
            if album:
                out["album"] = album

        name = compose_name(display_sender)
        from_out: dict = {
            "id": display_sender.id or synthetic_id(name or ""),
            "username": display_sender.username,
            "photo": display_sender.photo,
            "emoji_status": display_sender.emoji_status,
            "first_name": display_sender.first_name,
            "last_name": display_sender.last_name,
        }
        if is_first_in_streak:
            from_out["name"] = name
        else:
            if not from_out.get("first_name") and name:
                parts = name.split(" ", 1)
                from_out["first_name"] = parts[0]
                if len(parts) > 1:
                    from_out["last_name"] = parts[1]
            from_out["name"] = False
        if is_synthetic_id(from_out["id"]):
            from_out["synthetic"] = True
        if display_sender.accent_color_id is not None:
            from_out["accentColorId"] = display_sender.accent_color_id
        if display_sender.background_emoji_id:
            from_out["backgroundEmojiId"] = display_sender.background_emoji_id
        if display_private:
            from_out["photo"] = False
            from_out["emoji_status"] = None
        out["from"] = from_out
        out["chatId"] = from_out["id"]

        if tag_text and deps.show_sender_tag:
            out["senderTag"] = tag_text
            if author_role:
                out["senderTagRole"] = author_role
            else:
                out["senderTagRole"] = "member"

        via_bot = getattr(source, "via_bot", None)
        if via_bot is not None and getattr(via_bot, "username", None):
            out["viaBot"] = via_bot.username

        if text:
            out["text"] = str(text)
        if entities:
            out["entities"] = entities

        if deps.show_reply and reply_source is not None:
            out["replyMessage"] = _build_reply_message(
                reply_source,
                reply_sender,
                getattr(source, "quote", None),
                deps.lang,
            )
        else:
            out["replyMessage"] = {}

        if forward:
            out["forward"] = forward

        if deps.show_topic:
            topic = _resolve_topic(source)
            if topic:
                out["topic"] = topic

        if _apply_checklist(out, source, deps.lang):
            pass
        elif not out.get("text") and getattr(source, "story", None) is not None:
            out["story"] = {"label": _t(deps.lang, "bot.msg.quote.kind_story")}
            out["text"] = "📖 " + _t(deps.lang, "bot.msg.quote.kind_story")
        elif not out.get("text"):
            special = _special_text(source, deps.lang)
            if special:
                out["text"] = special
            else:
                service = _service_line(source, deps.lang)
                if service:
                    out["text"] = service

        if (
            not out.get("text")
            and not out.get("media")
            and not out.get("album")
            and not out.get("voice")
            and not out.get("document")
            and not out.get("audio")
            and not out.get("rich")
        ):
            unsupported = _t(deps.lang, "bot.msg.quote.unsupported")
            out["text"] = unsupported
            out["entities"] = [
                {
                    "type": "italic",
                    "offset": 0,
                    "length": len(unsupported.encode("utf-16-le")) // 2,
                }
            ]

        messages_out.append(out)
        last_sender_id = effective_sender_id

    for index in range(len(messages_out) - 1):
        if messages_out[index].get("chatId") == messages_out[index + 1].get("chatId"):
            messages_out[index]["avatar"] = False

    return AssembledQuote(
        messages=messages_out,
        privacy=privacy,
        private_ids=list(private_ids),
    )
