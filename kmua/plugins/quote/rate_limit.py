"""In-process flood control for the quote pipeline (ported from quote-bot)."""

from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass

from kmua.config import app_config


class TokenBucket:
    def __init__(self, capacity: int, refill_seconds: float, max_keys: int = 10_000):
        self.capacity = capacity
        self.refill_seconds = refill_seconds
        self.max_keys = max_keys
        self.buckets: OrderedDict[int, list[float]] = OrderedDict()

    def _refill(self, bucket: list[float], now: float) -> None:
        earned = int((now - bucket[1]) / self.refill_seconds)
        if earned <= 0:
            return
        bucket[0] = min(self.capacity, bucket[0] + earned)
        bucket[1] = now if bucket[0] >= self.capacity else bucket[1] + earned * self.refill_seconds

    def has(self, key: int, now: float) -> bool:
        bucket = self.buckets.get(key)
        if bucket is None:
            return True
        self._refill(bucket, now)
        return bucket[0] > 0

    def take(self, key: int, now: float) -> None:
        bucket = self.buckets.get(key)
        if bucket is None:
            bucket = [float(self.capacity), now]
            self.buckets[key] = bucket
            if len(self.buckets) > self.max_keys:
                self.buckets.popitem(last=False)
        else:
            self.buckets.move_to_end(key)
            self._refill(bucket, now)
        if bucket[0] > 0:
            bucket[0] -= 1

    def retry_after(self, key: int, now: float) -> int:
        bucket = self.buckets.get(key)
        if bucket is None or bucket[0] > 0:
            return 0
        return max(1, int(bucket[1] + self.refill_seconds - now + 0.999))


_per_user = TokenBucket(5, 3.0)
_per_chat = TokenBucket(10, 1.5)
_notice_interval = 30.0
_noticed: OrderedDict[int, float] = OrderedDict()


@dataclass
class RateDecision:
    ok: bool
    notify: bool = False
    retry_after_seconds: int = 0


def check_quote_rate(user_id: int | None, chat_id: int, now: float | None = None) -> RateDecision:
    now = time.monotonic() if now is None else now
    if user_id is not None and user_id in app_config.owners:
        return RateDecision(ok=True)
    in_group = chat_id < 0
    user_ok = user_id is None or _per_user.has(user_id, now)
    chat_ok = not in_group or _per_chat.has(chat_id, now)
    if user_ok and chat_ok:
        if user_id is not None:
            _per_user.take(user_id, now)
        if in_group:
            _per_chat.take(chat_id, now)
        return RateDecision(ok=True)
    retry = max(
        _per_user.retry_after(user_id, now) if user_id is not None else 0,
        _per_chat.retry_after(chat_id, now) if in_group else 0,
        1,
    )
    last = _noticed.get(chat_id)
    notify = last is None or now - last >= _notice_interval
    if notify:
        _noticed[chat_id] = now
        if len(_noticed) > 10_000:
            _noticed.popitem(last=False)
    return RateDecision(ok=False, notify=notify, retry_after_seconds=retry)
