"""Render option resolution, ported from quote-bot's render.ts."""

from __future__ import annotations

import random
from dataclasses import dataclass

from .color import ColorSpec, DEFAULT_BACKGROUND, build_background_color
from .parse_args import ParsedQuoteArgs

DEFAULT_STICKER_EMOJI = "💜"

QUOTE_STYLES = ("glass", "classic")
QUOTE_BACKDROPS = ("doodle", "mesh", "aurora")
QUOTE_FORMATS = ("sticker", "image", "png")

_BASE_WIDTH = 512
_BASE_HEIGHT = 512 * 1.5
_WIDE_WIDTH_FACTOR = 1.2
_TALL_HEIGHT_FACTOR = 15
_SCALE_MIN = 1
_SCALE_MAX = 20


@dataclass
class RenderSpec:
    type: str
    format: str
    width: int
    height: int
    scale: float
    delivery: str


def resolve_render_spec(flag: ParsedQuoteArgs) -> RenderSpec:
    width = float(_BASE_WIDTH)
    height = float(_BASE_HEIGHT)
    scale: float = 2
    if flag.png or flag.img:
        width *= _WIDE_WIDTH_FACTOR
        height *= _TALL_HEIGHT_FACTOR
        scale *= 1.5
    quote_type = "quote"
    if flag.img:
        quote_type = "image"
    if flag.png:
        quote_type = "png"
    if flag.stories:
        width *= _WIDE_WIDTH_FACTOR
        height *= _TALL_HEIGHT_FACTOR
        scale = 3
        quote_type = "stories"
    delivery = "document" if flag.png else ("sticker" if quote_type == "quote" else "photo")
    fmt = "webp" if delivery == "sticker" else "png"
    raw_scale = flag.scale if flag.scale is not None else scale
    return RenderSpec(
        type=quote_type,
        format=fmt,
        width=round(width),
        height=round(height),
        scale=min(_SCALE_MAX, max(_SCALE_MIN, raw_scale)),
        delivery=delivery,
    )


def resolve_background_color(
    flag_color: ColorSpec | None,
    setting: str | None,
    rng=random.random,
) -> str:
    if flag_color is not None:
        return build_background_color(flag_color, rng)
    if setting == "random":
        return build_background_color(ColorSpec(kind="random"), rng)
    if setting:
        return setting
    return DEFAULT_BACKGROUND


def resolve_sticker_emojis(suffix: str | None) -> list[str]:
    if suffix and suffix != "random":
        return [suffix]
    return [DEFAULT_STICKER_EMOJI]


def resolve_emoji_brand(setting: str | None) -> str:
    return setting or "apple"


def resolve_delivery(
    requested: str, requested_type: str, rendered_type: str, is_guest: bool = False
) -> str:
    if requested == "sticker" and not is_guest and rendered_type != requested_type:
        return "photo"
    return requested
