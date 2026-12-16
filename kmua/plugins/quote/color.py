"""Background color parser ported from quote-bot.

The renderer accepts ``A/B`` gradients, ``//X`` auto-gradients and plain CSS
colors. We normalize bare hex tokens and validate named/rgb colors before
sending them, so an unrecognized token never renders as black.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass

DEFAULT_BACKGROUND = "//#292232"

_HEX_RE = re.compile(r"^#?([0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$")
_RGB_RE = re.compile(r"^rgba?\(\d{1,3},\d{1,3},\d{1,3}(,(0|1|0?\.\d+))?\)$")

# The 148 CSS named colors (lowercased).
CSS_COLOR_NAMES = frozenset(
    {
        "aliceblue", "antiquewhite", "aqua", "aquamarine", "azure", "beige",
        "bisque", "black", "blanchedalmond", "blue", "blueviolet", "brown",
        "burlywood", "cadetblue", "chartreuse", "chocolate", "coral",
        "cornflowerblue", "cornsilk", "crimson", "cyan", "darkblue", "darkcyan",
        "darkgoldenrod", "darkgray", "darkgreen", "darkgrey", "darkkhaki",
        "darkmagenta", "darkolivegreen", "darkorange", "darkorchid", "darkred",
        "darksalmon", "darkseagreen", "darkslateblue", "darkslategray",
        "darkslategrey", "darkturquoise", "darkviolet", "deeppink",
        "deepskyblue", "dimgray", "dimgrey", "dodgerblue", "firebrick",
        "floralwhite", "forestgreen", "fuchsia", "gainsboro", "ghostwhite",
        "gold", "goldenrod", "gray", "green", "greenyellow", "grey", "honeydew",
        "hotpink", "indianred", "indigo", "ivory", "khaki", "lavender",
        "lavenderblush", "lawngreen", "lemonchiffon", "lightblue", "lightcoral",
        "lightcyan", "lightgoldenrodyellow", "lightgray", "lightgreen",
        "lightgrey", "lightpink", "lightsalmon", "lightseagreen",
        "lightskyblue", "lightslategray", "lightslategrey", "lightsteelblue",
        "lightyellow", "lime", "limegreen", "linen", "magenta", "maroon",
        "mediumaquamarine", "mediumblue", "mediumorchid", "mediumpurple",
        "mediumseagreen", "mediumslateblue", "mediumspringgreen",
        "mediumturquoise", "mediumvioletred", "midnightblue", "mintcream",
        "mistyrose", "moccasin", "navajowhite", "navy", "oldlace", "olive",
        "olivedrab", "orange", "orangered", "orchid", "palegoldenrod",
        "palegreen", "paleturquoise", "palevioletred", "papayawhip",
        "peachpuff", "peru", "pink", "plum", "powderblue", "purple",
        "rebeccapurple", "red", "rosybrown", "royalblue", "saddlebrown",
        "salmon", "sandybrown", "seagreen", "seashell", "sienna", "silver",
        "skyblue", "slateblue", "slategray", "slategrey", "snow",
        "springgreen", "steelblue", "tan", "teal", "thistle", "tomato",
        "turquoise", "violet", "wheat", "white", "whitesmoke", "yellow",
        "yellowgreen",
    }
)


@dataclass(frozen=True)
class ColorSpec:
    kind: str
    color: str | None = None
    base: str | None = None
    from_color: str | None = None
    to_color: str | None = None


def _normalize_one(token: str) -> str | None:
    value = token.strip().lower()
    if not value:
        return None
    if _HEX_RE.match(value):
        return f"#{value.lstrip('#')}"
    if _RGB_RE.match(value):
        return value
    if value in CSS_COLOR_NAMES:
        return value
    return None


def _normalize_side(token: str) -> str | None:
    if token.strip().lower() == "random":
        return "random"
    return _normalize_one(token)


def parse_color(token: str) -> ColorSpec | None:
    """Parse one `/q <color>` token, or return None if it is not a color."""
    value = token.strip()
    lower = value.lower()
    if lower == "transparent":
        return ColorSpec(kind="transparent")
    if lower == "random":
        return ColorSpec(kind="random")
    if value.startswith("//"):
        base = _normalize_side(value[2:])
        return ColorSpec(kind="auto_gradient", base=base) if base else None
    if "/" in value:
        parts = value.split("/")
        if len(parts) != 2:
            return None
        from_color = _normalize_side(parts[0])
        to_color = _normalize_side(parts[1])
        if from_color and to_color:
            return ColorSpec(kind="gradient", from_color=from_color, to_color=to_color)
        return None
    solid = _normalize_one(value)
    return ColorSpec(kind="solid", color=solid) if solid else None


def random_hex_color(rng=random.random) -> str:
    return f"#{int(rng() * 0x1000000):06x}"


def build_background_color(spec: ColorSpec, rng=random.random) -> str:
    def side(value: str | None) -> str:
        return random_hex_color(rng) if value == "random" else (value or "")

    match spec.kind:
        case "transparent":
            return "rgba(0,0,0,0)"
        case "solid":
            return spec.color or DEFAULT_BACKGROUND
        case "auto_gradient":
            return f"//{side(spec.base)}"
        case "gradient":
            return f"{side(spec.from_color)}/{side(spec.to_color)}"
        case "random":
            return f"{random_hex_color(rng)}/{random_hex_color(rng)}"
    return DEFAULT_BACKGROUND
