"""Instance-local, memory-bounded cache for parsed history chunks."""

from __future__ import annotations

import time
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from datetime import datetime

import pandas as pd
from cachetools import TLRUCache

_ENTRY_OVERHEAD = 512


@dataclass
class CacheEntry:
    frame: pd.DataFrame
    resolution: str
    chunk_start: pd.Timestamp
    chunk_end: pd.Timestamp
    stored_at: float
    ttl: float


class _SizedTLRU(TLRUCache):
    """TLRUCache with observable LRU eviction counts."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.evictions = 0

    def popitem(self):
        item = super().popitem()
        self.evictions += 1
        return item


class HistoryCache:
    """Thread-unsafe per-client history cache with a shared byte budget."""

    def __init__(
        self,
        max_bytes: int = 64 * 1024 * 1024,
        *,
        timer: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] | None = None,
    ) -> None:
        if max_bytes < 0:
            raise ValueError("max_bytes must be non-negative")
        self.max_bytes = int(max_bytes)
        self._timer = timer
        self._wall_clock = wall_clock or (lambda: datetime.now().astimezone())
        self.hits = 0
        self.misses = 0
        self.expirations = 0
        self._cache = _SizedTLRU(
            maxsize=self.max_bytes,
            timer=self._timer,
            ttu=lambda _key, value, now: now + value.ttl,
            getsizeof=self._sizeof,
        ) if self.max_bytes else None

    @staticmethod
    def _sizeof(entry: CacheEntry) -> int:
        return int(entry.frame.memory_usage(index=True, deep=True).sum()) + _ENTRY_OVERHEAD

    @staticmethod
    def ttl_for(chunk_start: pd.Timestamp, chunk_end: pd.Timestamp, now: datetime) -> float:
        current = pd.Timestamp(now).tz_convert(chunk_start.tz)
        if chunk_start <= current < chunk_end:
            return 5 * 60
        age = current - chunk_end
        if age <= pd.Timedelta(days=2):
            return 30 * 60
        if age <= pd.Timedelta(days=7):
            return 6 * 60 * 60
        return 24 * 60 * 60

    def get(self, key: Hashable) -> pd.DataFrame | None:
        if self._cache is None:
            self.misses += 1
            return None
        self.expirations += len(self._cache.expire())
        try:
            entry = self._cache[key]
        except KeyError:
            self.misses += 1
            return None
        self.hits += 1
        return entry.frame.copy(deep=True)

    def put(
        self,
        key: Hashable,
        frame: pd.DataFrame,
        resolution: str,
        chunk_start: pd.Timestamp,
        chunk_end: pd.Timestamp,
    ) -> bool:
        if self._cache is None:
            return False
        entry = CacheEntry(
            frame.copy(deep=True), resolution, chunk_start, chunk_end,
            self._timer(), self.ttl_for(chunk_start, chunk_end, self._wall_clock()),
        )
        if self._sizeof(entry) > self.max_bytes:
            return False
        self.expirations += len(self._cache.expire())
        self._cache[key] = entry
        return key in self._cache

    def clear(self) -> None:
        if self._cache is not None:
            self._cache.clear()
        self.hits = self.misses = self.expirations = 0

    def remove(self, key: Hashable) -> None:
        if self._cache is None:
            return
        self.expirations += len(self._cache.expire())
        self._cache.pop(key, None)

    def info(self) -> dict[str, int | float]:
        if self._cache is None:
            return {
                "entries": 0, "memory_bytes": 0, "capacity_bytes": 0,
                "hits": self.hits, "misses": self.misses, "hit_rate": 0.0,
                "expirations": self.expirations, "evictions": 0,
            }
        self.expirations += len(self._cache.expire())
        total = self.hits + self.misses
        return {
            "entries": len(self._cache), "memory_bytes": self._cache.currsize,
            "capacity_bytes": self.max_bytes, "hits": self.hits, "misses": self.misses,
            "hit_rate": self.hits / total if total else 0.0,
            "expirations": self.expirations, "evictions": self._cache.evictions,
        }
