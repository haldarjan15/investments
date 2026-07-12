"""Live price lookup for portfolio holdings, via Yahoo Finance (yfinance).

Prices are cached in-memory for a short TTL so repeated page loads don't
re-hit the network. Any fetch failure is swallowed — callers fall back to the
CSV snapshot when a ticker isn't returned.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

CACHE_TTL_SECONDS = 300  # 5 minutes


@dataclass
class Quote:
    price: float
    prev_close: float | None
    fetched_at: float

    @property
    def change_pct(self) -> float | None:
        if not self.prev_close:
            return None
        return (self.price - self.prev_close) / self.prev_close * 100.0


# ticker -> Quote
_CACHE: dict[str, Quote] = {}


def _fetch(tickers: list[str]) -> None:
    """Fetch quotes for the given tickers and populate the cache.

    Imported lazily so the app still starts (in snapshot mode) if yfinance or
    the network is unavailable.
    """
    if not tickers:
        return
    try:
        import yfinance as yf
    except ImportError:
        return

    now = time.time()
    try:
        batch = yf.Tickers(" ".join(tickers))
    except Exception:
        return

    for t in tickers:
        try:
            fi = batch.tickers[t].fast_info
            price = getattr(fi, "last_price", None)
            prev = getattr(fi, "previous_close", None)
            if price is not None and price > 0:
                _CACHE[t] = Quote(price=float(price),
                                  prev_close=float(prev) if prev else None,
                                  fetched_at=now)
        except Exception:
            continue  # leave this ticker to fall back to the CSV


def get_quotes(tickers: list[str]) -> dict[str, Quote]:
    """Return cached quotes for tickers, fetching any that are stale/missing."""
    now = time.time()
    unique = sorted({t.strip().upper() for t in tickers if t and t.strip()})
    stale = [t for t in unique if t not in _CACHE or now - _CACHE[t].fetched_at > CACHE_TTL_SECONDS]
    _fetch(stale)
    return {t: _CACHE[t] for t in unique if t in _CACHE}


_FX_CACHE: dict[str, Quote] = {}


def get_fx(pair: str = "USDINR=X") -> Quote | None:
    """Return a cached FX quote (e.g. USD->INR). None if unavailable."""
    now = time.time()
    cached = _FX_CACHE.get(pair)
    if cached and now - cached.fetched_at <= CACHE_TTL_SECONDS:
        return cached
    try:
        import yfinance as yf
        fi = yf.Ticker(pair).fast_info
        price = getattr(fi, "last_price", None)
        if price and price > 0:
            _FX_CACHE[pair] = Quote(price=float(price), prev_close=None, fetched_at=now)
    except Exception:
        pass
    return _FX_CACHE.get(pair)


def newest_fetch_time(tickers: list[str]) -> float | None:
    """Most recent fetch timestamp across the given tickers (for a freshness label)."""
    times = [_CACHE[t.strip().upper()].fetched_at
             for t in tickers if t.strip().upper() in _CACHE]
    return max(times) if times else None
