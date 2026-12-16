"""HTTP client for the quote-api image renderer."""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from kmua.common.http import get_shared_http_client
from kmua.config import app_config
from kmua.logger import logger


class QuoteApiError(Exception):
    """quote-api answered with a 4xx/5xx error."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.message = message
        self.status = status


class QuoteApiUnavailableError(Exception):
    """quote-api was unreachable (network error / timeout)."""

    def __init__(self, cause: object):
        super().__init__("quote-api unreachable")
        self.cause = cause


@dataclass
class QuoteApiResult:
    image: bytes
    quote_type: str
    width: int | None
    height: int | None


def _error_message(response: httpx.Response) -> str:
    text = response.text
    try:
        parsed = response.json()
        if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
            message = parsed["error"].get("message")
            if message:
                return str(message)
    except Exception:
        pass
    return text or f"HTTP {response.status_code}"


def _strip_none(value):
    if isinstance(value, dict):
        return {k: _strip_none(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_strip_none(v) for v in value]
    return value


async def generate_quote(request: dict) -> QuoteApiResult:
    url = f"{app_config.quote_api_url.rstrip('/')}/generate.webp"
    payload = _strip_none(
        {
            **request,
            "botToken": app_config.token,
            "apiRoot": app_config.quote_bot_api_root,
        }
    )
    client = get_shared_http_client()
    try:
        response = await client.post(
            url,
            json=payload,
            timeout=httpx.Timeout(app_config.quote_api_timeout, connect=10.0),
        )
    except Exception as e:
        logger.warning(f"quote-api request failed: {e.__class__.__name__}: {e}")
        raise QuoteApiUnavailableError(e) from e

    if response.status_code >= 400:
        raise QuoteApiError(_error_message(response), response.status_code)

    def header_number(name: str) -> int | None:
        raw = response.headers.get(name)
        if raw is None:
            return None
        try:
            return int(raw)
        except ValueError:
            return None

    return QuoteApiResult(
        image=response.content,
        quote_type=response.headers.get("quote-type") or request.get("type", "quote"),
        width=header_number("quote-width"),
        height=header_number("quote-height"),
    )
