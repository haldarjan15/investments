"""Cached, explainable stock analysis built on the optional yfinance package.

The analyser deliberately treats every external field as optional. A ticker can
still receive a technical-only result when Yahoo has no news or fundamentals.
"""

from __future__ import annotations

import math
import re
import time
from datetime import datetime, timezone

ANALYSIS_TTL_SECONDS = 900
DEFAULT_TICKERS = "AAPL,MSFT,NVDA,AMZN,GOOGL,META,TSLA"
_CACHE: dict[str, tuple[float, dict]] = {}


def clear_cache() -> None:
    """Forget completed analyses so the next request fetches fresh data."""
    _CACHE.clear()


def _number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def _series(frame, name: str) -> list[float]:
    if frame is None or name not in frame:
        return []
    return [_number(value) for value in frame[name].tolist() if _number(value) is not None]


def _sma(values: list[float], period: int) -> float | None:
    return sum(values[-period:]) / period if len(values) >= period else None


def _rsi(values: list[float], period: int = 14) -> float | None:
    if len(values) <= period:
        return None
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(change, 0) for change in changes[-period:]]
    losses = [max(-change, 0) for change in changes[-period:]]
    average_loss = sum(losses) / period
    if average_loss == 0:
        return 100.0
    return 100.0 - (100.0 / (1.0 + sum(gains) / period / average_loss))


def _ema(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    result = sum(values[:period]) / period
    multiplier = 2 / (period + 1)
    for value in values[period:]:
        result = (value - result) * multiplier + result
    return result


def _macd(values: list[float]) -> tuple[float | None, float | None]:
    if len(values) < 35:
        return None, None
    fast = _ema(values, 12)
    slow = _ema(values, 26)
    if fast is None or slow is None:
        return None, None
    macd = fast - slow
    # A current MACD value is useful even when a complete signal history is not.
    signal = _ema([_ema(values[:i], 12) - _ema(values[:i], 26)
                   for i in range(26, len(values) + 1)
                   if _ema(values[:i], 12) is not None and _ema(values[:i], 26) is not None], 9)
    return macd, signal


def _candle_patterns(frame) -> list[str]:
    if frame is None or len(frame) < 2:
        return []
    rows = frame.tail(5).to_dict("records")
    patterns = []
    current = rows[-1]
    previous = rows[-2]
    current_open, current_close = _number(current.get("Open")), _number(current.get("Close"))
    previous_open, previous_close = _number(previous.get("Open")), _number(previous.get("Close"))
    high, low = _number(current.get("High")), _number(current.get("Low"))
    if None not in (current_open, current_close, previous_open, previous_close, high, low):
        body = abs(current_close - current_open)
        upper = high - max(current_open, current_close)
        lower = min(current_open, current_close) - low
        if current_close > previous_open and current_open < previous_close and previous_close < previous_open:
            patterns.append("Bullish engulfing")
        if current_close < previous_open and current_open > previous_close and previous_close > previous_open:
            patterns.append("Bearish engulfing")
        if body <= (high - low) * 0.12:
            patterns.append("Doji")
        elif lower >= body * 2 and upper <= body:
            patterns.append("Hammer")
    if len(rows) >= 3:
        first, middle, last = rows[-3:]
        opens = [_number(row.get("Open")) for row in (first, middle, last)]
        closes = [_number(row.get("Close")) for row in (first, middle, last)]
        if all(value is not None for value in opens + closes):
            if closes[0] < opens[0] and abs(closes[1] - opens[1]) < abs(closes[0] - opens[0]) * 0.6 and closes[2] > opens[2] and closes[2] > (opens[0] + closes[0]) / 2:
                patterns.append("Morning star")
            if closes[0] > opens[0] and abs(closes[1] - opens[1]) < abs(closes[0] - opens[0]) * 0.6 and closes[2] < opens[2] and closes[2] < (opens[0] + closes[0]) / 2:
                patterns.append("Evening star")
    return patterns


def _sentiment(headlines: list[dict]) -> tuple[float, str, list[str], list[str]]:
    positive = re.compile(r"beat|beats|upgrade|growth|record|surge|raises|strong|partnership|buy", re.I)
    negative = re.compile(r"miss|downgrade|lawsuit|litigation|probe|cuts|weak|fall|warning|recall|fraud", re.I)
    impact = re.compile(r"earnings|guidance|lawsuit|litigation|merger|acquisition|acquire|takeover", re.I)
    score = 0
    drivers, events = [], []
    for item in headlines:
        text = f"{item.get('title', '')} {item.get('summary', '')}"
        if positive.search(text):
            score += 1
            drivers.append(f"Positive: {item.get('title', 'headline')}")
        elif negative.search(text):
            score -= 1
            drivers.append(f"Negative: {item.get('title', 'headline')}")
        if impact.search(text):
            events.append(item.get("title", "High-impact event"))
    normalized = max(-1.0, min(1.0, score / max(1, len(headlines))))
    label = "Positive" if normalized > 0.15 else "Negative" if normalized < -0.15 else "Neutral"
    return normalized, label, drivers[:3], events[:3]


def _history(ticker: str):
    try:
        import yfinance as yf
        stock = yf.Ticker(ticker)
        daily = stock.history(period="1y", interval="1d", auto_adjust=False)
        hourly = stock.history(period="730d", interval="1h", auto_adjust=False)
        return stock, daily, hourly
    except Exception:
        return None, None, None


def _news(stock) -> list[dict]:
    try:
        cutoff = time.time() - 72 * 60 * 60
        items = []
        for item in (stock.news or []):
            content = item.get("content", item)
            timestamp = content.get("providerPublishTime") or content.get("pubDate")
            if isinstance(timestamp, str):
                timestamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()
            if timestamp and timestamp < cutoff:
                continue
            items.append({
                "title": content.get("title", "Untitled headline"),
                "summary": content.get("summary", content.get("description", "")) or "",
                "source": (content.get("provider") or {}).get("displayName", "Yahoo Finance") if isinstance(content.get("provider"), dict) else content.get("publisher", "Yahoo Finance"),
                "timestamp": datetime.fromtimestamp(timestamp, timezone.utc).strftime("%d %b %H:%M UTC") if timestamp else "Recent",
            })
        return items[:6]
    except Exception:
        return []


def _fundamentals(stock) -> dict:
    try:
        info = stock.info or {}
        return {"pe": _number(info.get("trailingPE")), "market_cap": _number(info.get("marketCap")),
                "sector": info.get("sector") or "Unknown", "earnings_date": str(info.get("nextEarningsDate", "Not available"))}
    except Exception:
        return {"pe": None, "market_cap": None, "sector": "Unavailable", "earnings_date": "Not available"}


def _market_context() -> dict:
    result = {}
    try:
        import yfinance as yf
        for symbol, label in (("SPY", "S&P 500"), ("QQQ", "Nasdaq"), ("^VIX", "VIX")):
            frame = yf.Ticker(symbol).history(period="3mo", interval="1d", auto_adjust=False)
            closes = _series(frame, "Close")
            result[label] = {"change_pct": ((closes[-1] / closes[-21]) - 1) * 100 if len(closes) >= 21 else None,
                             "value": closes[-1] if closes else None}
        sectors = {"XLK": "Technology", "XLF": "Financials", "XLE": "Energy", "XLV": "Healthcare", "XLI": "Industrials"}
        for symbol, label in sectors.items():
            frame = yf.Ticker(symbol).history(period="1mo", interval="1d", auto_adjust=False)
            closes = _series(frame, "Close")
            result[f"Sector: {label}"] = {"change_pct": ((closes[-1] / closes[0]) - 1) * 100 if len(closes) >= 2 else None,
                                           "value": closes[-1] if closes else None}
    except Exception:
        pass
    return result


def _analyse_one(ticker: str, context: dict) -> dict:
    stock, daily, hourly = _history(ticker)
    closes, volumes = _series(daily, "Close"), _series(daily, "Volume")
    patterns = _candle_patterns(daily)
    rsi, sma20, sma50 = _rsi(closes), _sma(closes, 20), _sma(closes, 50)
    macd, signal = _macd(closes)
    signals, technical = [], 0.0
    if patterns:
        bullish = any("Bullish" in p or p in ("Hammer", "Morning star") for p in patterns)
        technical += 1 if bullish else -1
        signals.append(f"{', '.join(patterns)} ({'bullish' if bullish else 'bearish/indecisive'})")
    if rsi is not None:
        if rsi < 35: technical += 0.8; signals.append(f"RSI {rsi:.0f} suggests oversold")
        elif rsi > 70: technical -= 0.8; signals.append(f"RSI {rsi:.0f} suggests overbought")
        else: signals.append(f"RSI {rsi:.0f} is neutral")
    if sma20 and sma50:
        technical += 0.7 if sma20 > sma50 else -0.7
        signals.append(f"20/50-day averages {'bullish' if sma20 > sma50 else 'bearish'}")
    if macd is not None and signal is not None:
        technical += 0.7 if macd > signal else -0.7
        signals.append(f"MACD {'above' if macd > signal else 'below'} signal")
    if len(volumes) >= 21 and volumes[-1] > _sma(volumes[:-1], 20) * 1.5:
        signals.append("Volume spike above 20-day average")
        technical += 0.35 if closes[-1] >= closes[-2] else -0.35
    headlines = _news(stock) if stock else []
    sentiment, sentiment_label, news_drivers, impact_events = _sentiment(headlines)
    market_alignment = 0.0
    spy = context.get("S&P 500", {}).get("change_pct")
    if spy is not None and closes and sma20:
        market_alignment = 0.5 if spy > 0 and closes[-1] > sma20 else -0.5 if spy < 0 and closes[-1] < sma20 else 0.0
    raw = technical + sentiment * 2 + market_alignment
    score = round(max(0, min(100, 50 + raw * 10)))
    recommendation = "BUY" if score >= 60 else "SELL / AVOID" if score <= 40 else "WATCH"
    direction = "buy" if score >= 60 else "sell" if score <= 40 else "watch"
    available = bool(closes)
    rationale = (f"{recommendation.title()} signal from {', '.join(signals[:2]) or 'limited technical data'}; "
                 f"news is {sentiment_label.lower()} and market alignment is {market_alignment:+.1f}.")
    chart = []
    if daily is not None:
        for offset, (index, row) in enumerate(daily.tail(120).iterrows()):
            close = _number(row.get("Close"))
            if close is not None:
                chart.append({"date": index.strftime("%Y-%m-%d"), "open": _number(row.get("Open")),
                              "high": _number(row.get("High")), "low": _number(row.get("Low")),
                              "close": close, "sma20": _sma(closes[:len(closes) - len(daily.tail(120)) + offset + 1], 20),
                              "sma50": _sma(closes[:len(closes) - len(daily.tail(120)) + offset + 1], 50)})
    return {"ticker": ticker, "score": score, "recommendation": recommendation, "direction": direction,
            "rationale": rationale, "signals": signals, "news_drivers": news_drivers, "impact_events": impact_events,
            "sentiment": sentiment_label, "fundamentals": _fundamentals(stock) if stock else {},
            "news": headlines, "chart": chart, "data_quality": "Technical data available" if available else "No market data returned",
            "intraday_candles": len(hourly) if hourly is not None else 0, "technical_score": round(technical, 2),
            "market_context": context}


def analyse(tickers: list[str]) -> dict:
    clean = sorted({ticker.strip().upper() for ticker in tickers if re.fullmatch(r"[A-Za-z][A-Za-z0-9.\-]{0,9}", ticker.strip())})
    clean = clean[:40]
    key = ",".join(clean)
    cached = _CACHE.get(key)
    if cached and time.time() - cached[0] < ANALYSIS_TTL_SECONDS:
        result = dict(cached[1])
        result["cached"] = True
        return result
    context = _market_context()
    rows = [_analyse_one(ticker, context) for ticker in clean]
    rows.sort(key=lambda row: row["score"], reverse=True)
    result = {"tickers": clean, "rows": rows, "buys": [row for row in rows if row["direction"] == "buy"][:5],
              "sells": sorted([row for row in rows if row["direction"] == "sell"], key=lambda row: row["score"])[:5],
              "market_context": context, "ran_at": datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC"),
              "cached": False, "cache_ttl_minutes": ANALYSIS_TTL_SECONDS // 60,
              "source_note": "Yahoo Finance via yfinance. Daily history covers 1 year; hourly history is requested up to Yahoo's retention limit."
              }
    _CACHE[key] = (time.time(), result)
    return result