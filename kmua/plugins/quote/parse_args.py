"""Parser for `/q` flags (ported from quote-bot)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .color import ColorSpec, parse_color

_ALIASES: dict[str, tuple[str, ...]] = {
    "reply": ("r", "reply"),
    "png": ("p", "png"),
    "img": ("i", "img"),
    "rate": ("rate",),
    "hidden": ("h", "hidden"),
    "media": ("m", "media"),
    "text": ("t", "text"),
    "crop": ("c", "crop"),
    "stories": ("s", "stories"),
}

_SCALE_RE = re.compile(r"^s([+-]?(?:\d*\.)?\d+)$")
_INT_RE = re.compile(r"^-?\d+$")


@dataclass
class ParsedQuoteArgs:
    reply: bool = False
    png: bool = False
    img: bool = False
    rate: bool = False
    hidden: bool = False
    media: bool = False
    text: bool = False
    crop: bool = False
    stories: bool = False
    count: int | None = None
    scale: float | None = None
    color: ColorSpec | None = None
    unknown: list[str] = field(default_factory=list)


def parse_quote_args(arg_string: str) -> ParsedQuoteArgs:
    result = ParsedQuoteArgs()
    for token in arg_string.strip().split():
        lower = token.lower()
        matched = False
        for key, aliases in _ALIASES.items():
            if lower in aliases:
                setattr(result, key, True)
                matched = True
                break
        if matched:
            continue
        scale = _SCALE_RE.match(lower)
        if scale:
            result.scale = float(scale.group(1))
            continue
        if result.count is None and _INT_RE.match(token):
            result.count = int(token)
            continue
        if result.color is None:
            color = parse_color(token)
            if color is not None:
                result.color = color
                continue
        result.unknown.append(token)
    return result
