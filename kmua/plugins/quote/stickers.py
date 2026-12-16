"""Sticker-pack helpers ported from quote-bot's /qs, /qd and /qpos."""

from __future__ import annotations

import io
import uuid
from dataclasses import dataclass

import pyrogram
from PIL import Image
from pyrogram import raw, utils

STICKER_LINK = "https://t.me/addstickers/"


@dataclass
class StickerSource:
    media: object
    file_id: str
    emoji: str | None = None
    animated: bool = False


def pick_sticker_source(reply: pyrogram.types.Message) -> StickerSource | None:
    sticker = getattr(reply, "sticker", None)
    if sticker is not None:
        return StickerSource(
            media=sticker,
            file_id=sticker.file_id,
            emoji=getattr(sticker, "emoji", None),
            animated=bool(
                getattr(sticker, "is_animated", False)
                or getattr(sticker, "is_video", False)
            ),
        )
    photo = getattr(reply, "photo", None)
    if photo is not None:
        return StickerSource(media=photo, file_id=photo.file_id, emoji=None)
    document = getattr(reply, "document", None)
    if document is not None and getattr(document, "mime_type", None) in (
        "image/jpeg",
        "image/png",
        "image/webp",
    ):
        return StickerSource(media=document, file_id=document.file_id, emoji=None)
    return None


async def download_sticker_source(
    client: pyrogram.Client, source: StickerSource
) -> bytes | None:
    try:
        data = await client.download_media(source.media, in_memory=True)
    except Exception:
        return None
    if data is None:
        return None
    if isinstance(data, bytes):
        return data
    if hasattr(data, "getvalue"):
        return data.getvalue()
    if hasattr(data, "read"):
        value = data.read()
        return value if isinstance(value, bytes) else None
    return None


def to_sticker_webp(image_bytes: bytes) -> bytes:
    with Image.open(io.BytesIO(image_bytes)) as img:
        img = img.convert("RGBA")
        img.thumbnail((512, 512))
        out = io.BytesIO()
        img.save(out, format="WEBP", quality=90, lossless=False)
        return out.getvalue()


def build_emoji_list(arg: str | None, source_emoji: str | None) -> list[str]:
    raw_text = f"{arg or ''}{source_emoji or ''}"
    emojis: list[str] = []
    current = ""
    for ch in raw_text:
        code = ord(ch)
        if (
            0x1F000 <= code <= 0x1FAFF
            or 0x2600 <= code <= 0x27BF
            or code in (0xFE0F, 0x200D)
        ):
            current += ch
        else:
            if current and current not in emojis:
                emojis.append(current)
            current = ""
        if len(emojis) >= 19:
            break
    if current and current not in emojis:
        emojis.append(current)
    if "🌟" not in emojis:
        emojis.append("🌟")
    return emojis[:20] or ["🌟"]


async def resolve_pack_owner(client: pyrogram.Client, chat_id: int) -> int | None:
    try:
        async for member in client.get_chat_members(
            chat_id, limit=200, filter=pyrogram.enums.ChatMembersFilter.ADMINISTRATORS
        ):
            if member.status == pyrogram.enums.ChatMemberStatus.OWNER:
                return member.user.id
    except Exception:
        pass
    return None


async def upload_sticker_document(
    client: pyrogram.Client, chat_id: int, webp_bytes: bytes
) -> raw.types.InputDocument:
    bio = io.BytesIO(webp_bytes)
    bio.name = "sticker.webp"
    uploaded = await client.save_file(bio)
    peer = await client.resolve_peer(chat_id)
    result = await client.invoke(
        raw.functions.messages.UploadMedia(
            peer=peer,
            media=raw.types.InputMediaUploadedDocument(
                file=uploaded,
                mime_type="image/webp",
                attributes=[
                    raw.types.DocumentAttributeFilename(file_name="sticker.webp"),
                    raw.types.DocumentAttributeSticker(
                        alt="",
                        stickerset=raw.types.InputStickerSetEmpty(),
                    ),
                ],
            ),
        )
    )
    document = result.document
    return raw.types.InputDocument(
        id=document.id,
        access_hash=document.access_hash,
        file_reference=document.file_reference,
    )


async def add_to_sticker_set(
    client: pyrogram.Client,
    *,
    owner_id: int,
    name: str,
    title: str,
    chat_id: int,
    webp_bytes: bytes,
    emojis: list[str],
    create: bool = False,
) -> None:
    document = await upload_sticker_document(client, chat_id, webp_bytes)
    item = raw.types.InputStickerSetItem(
        document=document, emoji=emojis[0] if emojis else "🌟"
    )
    if create:
        await client.invoke(
            raw.functions.stickers.CreateStickerSet(
                user_id=owner_id,
                title=title[:64],
                short_name=name,
                stickers=[item],
            )
        )
    else:
        await client.invoke(
            raw.functions.stickers.AddStickerToSet(
                stickerset=raw.types.InputStickerSetShortName(short_name=name),
                sticker=item,
            )
        )


async def remove_sticker_from_set(client: pyrogram.Client, file_id: str) -> None:
    media = utils.get_input_media_from_file_id(file_id)
    document = getattr(media, "id", None)
    if document is None:
        raise ValueError("sticker file id is not a document")
    await client.invoke(
        raw.functions.stickers.RemoveStickerFromSet(sticker=document)
    )


async def move_sticker_in_set(
    client: pyrogram.Client, file_id: str, position: int
) -> None:
    media = utils.get_input_media_from_file_id(file_id)
    document = getattr(media, "id", None)
    if document is None:
        raise ValueError("sticker file id is not a document")
    await client.invoke(
        raw.functions.stickers.ChangeStickerPosition(
            sticker=document, position=max(0, position)
        )
    )


async def sticker_set_has_sticker(
    client: pyrogram.Client, name: str, file_unique_id: str
) -> bool:
    try:
        result = await client.invoke(
            raw.functions.messages.GetStickerSet(
                stickerset=raw.types.InputStickerSetShortName(short_name=name),
                hash=0,
            )
        )
    except Exception:
        return False
    for document in getattr(result, "documents", None) or []:
        if getattr(document, "file_unique_id", None) == file_unique_id:
            return True
    return False


def new_pack_name(chat_id: int, bot_username: str) -> str:
    return f"g{uuid.uuid4().hex[:8]}_{abs(chat_id)}_by_{bot_username}".lower()
