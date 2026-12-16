"""Media conversion from pyrogram messages to quote-api payload fields."""

from __future__ import annotations

from typing import Any

from pyrogram import enums

MAX_FETCH_BYTES = 19 * 1024 * 1024
ALBUM_MAX = 10


def has_any_media(msg: Any) -> bool:
    return bool(
        getattr(msg, "photo", None)
        or getattr(msg, "sticker", None)
        or getattr(msg, "animation", None)
        or getattr(msg, "video", None)
        or getattr(msg, "video_note", None)
        or getattr(msg, "document", None)
        or getattr(msg, "audio", None)
        or getattr(msg, "voice", None)
        or getattr(msg, "paid_media", None)
        or getattr(msg, "story", None)
    )


def _thumb(media: Any) -> dict | None:
    thumbs = getattr(media, "thumbs", None) or []
    best = None
    best_area = -1
    for thumb in thumbs:
        area = (getattr(thumb, "width", 0) or 0) * (getattr(thumb, "height", 0) or 0)
        if area >= best_area:
            best_area = area
            best = thumb
    if best is not None:
        return {
            "file_id": getattr(best, "file_id", None),
            "width": getattr(best, "width", None),
            "height": getattr(best, "height", None),
        }
    return None


def _thumb_dict(thumb: Any) -> dict | None:
    if thumb is None:
        return None
    file_id = getattr(thumb, "file_id", None)
    if not file_id:
        return None
    return {
        "file_id": file_id,
        "width": getattr(thumb, "width", None),
        "height": getattr(thumb, "height", None),
    }


def _is_too_big(media: Any) -> bool:
    return (getattr(media, "file_size", 0) or 0) > MAX_FETCH_BYTES


def _thumb_or_file(media: Any) -> list[dict]:
    thumb = _thumb(media)
    if thumb and thumb.get("file_id"):
        return [thumb]
    file_id = getattr(media, "file_id", None)
    if file_id and not _is_too_big(media):
        return [{"file_id": file_id}]
    return []


def _file_meta(out: dict, media: Any) -> None:
    file_id = getattr(media, "file_id", None)
    if file_id:
        out["mediaFileId"] = file_id
    mime = getattr(media, "mime_type", None)
    if mime:
        out["mediaMimeType"] = mime
    file_name = getattr(media, "file_name", None)
    if file_name:
        out["mediaFileName"] = file_name


def _is_image_document(doc: Any) -> bool:
    mime = getattr(doc, "mime_type", None) or ""
    if mime.startswith("image/"):
        return True
    name = (getattr(doc, "file_name", None) or "").lower()
    return name.endswith(
        (".gif", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif", ".avif")
    )


def extract_media(src: Any, has_text: bool, crop: bool) -> dict:
    out: dict = {}
    include = (not has_text) or has_any_media(src)
    if not has_text:
        out["mediaCrop"] = crop
    if not include:
        return out

    photo = getattr(src, "photo", None)
    sticker = getattr(src, "sticker", None)
    animation = getattr(src, "animation", None)
    video = getattr(src, "video", None)
    video_note = getattr(src, "video_note", None)
    document = getattr(src, "document", None)
    audio = getattr(src, "audio", None)
    voice = getattr(src, "voice", None)
    paid_media = getattr(src, "paid_media", None)
    story = getattr(src, "story", None)

    if photo is not None:
        out["media"] = [
            {
                "file_id": photo.file_id,
                "width": getattr(photo, "width", None),
                "height": getattr(photo, "height", None),
            }
        ]
        out["mediaType"] = "photo"
    elif sticker is not None:
        thumb = _thumb(sticker)
        if getattr(sticker, "is_video", False) or getattr(sticker, "is_animated", False):
            out["media"] = [thumb or {"file_id": sticker.file_id}]
        else:
            out["media"] = [{"file_id": sticker.file_id}]
        out["mediaType"] = "sticker"
        out["stickerIsAnimated"] = bool(getattr(sticker, "is_animated", False))
        out["stickerIsVideo"] = bool(getattr(sticker, "is_video", False))
    elif animation is not None:
        thumb = _thumb(animation)
        out["media"] = (
            [thumb]
            if thumb
            else (
                [{"file_id": animation.file_id}]
                if getattr(animation, "file_id", None) and not _is_too_big(animation)
                else []
            )
        )
        out["mediaType"] = "animation"
        if getattr(animation, "duration", None) is not None:
            out["mediaDuration"] = animation.duration
        _file_meta(out, animation)
    elif video is not None:
        out["media"] = _thumb_or_file(video)
        out["mediaType"] = "video"
        if getattr(video, "duration", None) is not None:
            out["mediaDuration"] = video.duration
        _file_meta(out, video)
    elif video_note is not None:
        out["media"] = _thumb_or_file(video_note)
        out["mediaType"] = "video_note"
        _file_meta(out, video_note)
    elif document is not None:
        thumb = _thumb(document)
        if _is_image_document(document) and getattr(document, "file_id", None) and _is_too_big(document):
            if thumb:
                out["media"] = [thumb]
                out["mediaType"] = "photo"
            else:
                out["document"] = {}
                out["mediaType"] = "document"
                if getattr(document, "file_name", None):
                    out["document"]["file_name"] = document.file_name
                out["document"]["file_size"] = getattr(document, "file_size", None)
        elif _is_image_document(document) and getattr(document, "file_id", None):
            out["media"] = [{"file_id": document.file_id}]
            out["mediaType"] = "photo"
        else:
            out["document"] = {}
            out["mediaType"] = "document"
            if getattr(document, "file_name", None):
                out["document"]["file_name"] = document.file_name
            if getattr(document, "file_size", None) is not None:
                out["document"]["file_size"] = document.file_size
        _file_meta(out, document)
    elif audio is not None:
        audio_out: dict = {}
        out["audio"] = audio_out
        out["mediaType"] = "audio"
        if getattr(audio, "title", None):
            audio_out["title"] = audio.title
        if getattr(audio, "performer", None):
            audio_out["performer"] = audio.performer
        if getattr(audio, "duration", None) is not None:
            audio_out["duration"] = audio.duration
        thumb = _thumb(audio)
        if thumb and thumb.get("file_id"):
            audio_out["thumb"] = {"file_id": thumb["file_id"]}
        _file_meta(out, audio)
    elif paid_media is not None:
        media_items = getattr(paid_media, "media", None) or []
        first = media_items[0] if media_items else None
        first_type = getattr(first, "type", None) if first is not None else None
        if first_type in ("photo", enums.MessageMediaType.PHOTO, "PaidMediaPhoto"):
            photo_obj = getattr(first, "photo", None)
            if photo_obj is not None:
                out["media"] = [
                    {
                        "file_id": photo_obj.file_id,
                        "width": getattr(photo_obj, "width", None),
                        "height": getattr(photo_obj, "height", None),
                    }
                ]
                out["mediaType"] = "paid_photo"
        elif first is not None and getattr(first, "video", None) is not None:
            vthumb = _thumb(first.video)
            if vthumb:
                out["media"] = [vthumb]
                out["mediaType"] = "paid_video"
            else:
                out["mediaType"] = "paid_preview"
        else:
            out["mediaType"] = "paid_preview"
        stars = getattr(paid_media, "stars_amount", None)
        if stars is None:
            stars = getattr(paid_media, "star_count", None)
        if stars is not None:
            out["paidStars"] = stars
    elif story is not None:
        out["mediaType"] = "story"
        story_id = getattr(story, "id", None)
        if story_id is not None:
            out["storyId"] = story_id

    if voice is not None:
        voice_out: dict = {"duration": getattr(voice, "duration", None) or 0}
        waveform = getattr(voice, "waveform", None)
        if waveform:
            voice_out["waveform"] = list(waveform)
        if getattr(voice, "file_id", None):
            voice_out["fileId"] = voice.file_id
        if getattr(voice, "mime_type", None):
            voice_out["mimeType"] = voice.mime_type
        out["voice"] = voice_out

    if isinstance(out.get("media"), list) and not out["media"]:
        out.pop("media", None)
    if getattr(src, "has_media_spoiler", None):
        out["hasMediaSpoiler"] = True
    if getattr(src, "show_caption_above_media", None):
        out["captionAboveMedia"] = True
    return out


def album_item(msg: Any) -> dict | None:
    photo = getattr(msg, "photo", None)
    if photo is not None:
        return {
            "file_id": photo.file_id,
            "width": getattr(photo, "width", None),
            "height": getattr(photo, "height", None),
            "type": "photo",
        }
    video = getattr(msg, "video", None)
    animation = getattr(msg, "animation", None)
    media = video or animation
    if media is None:
        return None
    thumb = _thumb(media)
    file_id = (thumb or {}).get("file_id") if thumb else None
    if not file_id:
        file_id = getattr(media, "file_id", None)
    if not file_id:
        return None
    item = {
        "file_id": file_id,
        "width": (thumb or {}).get("width") if thumb else getattr(media, "width", None),
        "height": (thumb or {}).get("height") if thumb else getattr(media, "height", None),
        "type": "video" if video is not None else "animation",
    }
    duration = getattr(media, "duration", None)
    if duration is not None:
        item["duration"] = duration
    return item
