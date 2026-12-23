from datetime import datetime, timezone

import pandas as pd

from home_energy_flow.cache import CacheEntry, HistoryCache


def _frame(value=1.0):
    return pd.DataFrame(
        {"energy": [value]}, index=pd.DatetimeIndex(["2026-01-01"], tz="UTC")
    )


def test_cache_returns_defensive_copies_and_counts_hits():
    monotonic = [100.0]
    now = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    cache = HistoryCache(1024 * 1024, timer=lambda: monotonic[0], wall_clock=lambda: now)
    start = pd.Timestamp("2026-01-01", tz="UTC")
    end = pd.Timestamp("2026-01-02", tz="UTC")
    cache.put(("station", "day"), _frame(), "day", start, end)

    returned = cache.get(("station", "day"))
    returned.iloc[0, 0] = 99

    assert cache.get(("station", "day")).iloc[0, 0] == 1
    assert cache.info()["hits"] == 2
    assert cache.info()["entries"] == 1


def test_current_period_expires_after_short_ttl_using_monotonic_time():
    monotonic = [0.0]
    now = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    cache = HistoryCache(1024 * 1024, timer=lambda: monotonic[0], wall_clock=lambda: now)
    start = pd.Timestamp("2026-01-01", tz="UTC")
    end = pd.Timestamp("2026-01-02", tz="UTC")
    cache.put("current", _frame(), "day", start, end)
    monotonic[0] = 301.0

    assert cache.get("current") is None
    assert cache.info()["expirations"] == 1


def test_old_entries_expire_and_lru_eviction_respects_memory_budget():
    now = datetime(2026, 3, 10, tzinfo=timezone.utc)
    start = pd.Timestamp("2026-01-01", tz="UTC")
    end = pd.Timestamp("2026-01-02", tz="UTC")
    size = HistoryCache._sizeof(CacheEntry(_frame(), "day", start, end, 0.0, 0.0))
    cache = HistoryCache(size * 2 + 20, wall_clock=lambda: now)
    cache.put("oldest", _frame(1), "day", start, end)
    cache.put("recent", _frame(2), "day", start, end)
    cache.get("oldest")
    cache.put("newest", _frame(3), "day", start, end)

    assert cache.get("oldest") is not None
    assert cache.get("recent") is None
    assert cache.get("newest") is not None
    assert cache.info()["evictions"] == 1
    assert cache.info()["memory_bytes"] <= cache.info()["capacity_bytes"]


def test_oversized_and_disabled_cache_entries_are_not_stored():
    start = pd.Timestamp("2026-01-01", tz="UTC")
    end = pd.Timestamp("2026-01-02", tz="UTC")
    size = HistoryCache._sizeof(CacheEntry(_frame(), "day", start, end, 0.0, 0.0))
    too_small = HistoryCache(size - 1)
    disabled = HistoryCache(0)

    assert not too_small.put("large", _frame(), "day", start, end)
    assert too_small.get("large") is None
    assert not disabled.put("disabled", _frame(), "day", start, end)
    assert disabled.get("disabled") is None
