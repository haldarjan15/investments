"""Vested portfolio tracker.

Reads a Vested holdings CSV export and reports current value, invested amount,
and profit/loss per holding plus an overall summary.

Pure standard library — nothing to install.

Usage:
    python portfolio.py path/to/vested_holdings.csv
    python portfolio.py holdings.csv --sort pnl --top 10
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass


# ---------------------------------------------------------------------------
# Column detection
#
# Vested's exports (and most broker CSVs) vary in header wording, so instead of
# hard-coding column names we match each field against a list of known aliases.
# Matching is case-insensitive and ignores punctuation/whitespace.
# ---------------------------------------------------------------------------

COLUMN_ALIASES: dict[str, list[str]] = {
    "symbol": ["symbol", "ticker", "stock", "instrument", "scrip", "code"],
    "name": ["name", "company", "company name", "security", "security name", "stock name"],
    "quantity": [
        "quantity", "qty", "shares", "units", "holding", "holdings", "no of shares",
        "total shares held", "shares held", "total shares",
    ],
    "avg_cost": [
        "avg cost", "average cost", "avg price", "average price", "buy price",
        "avg buy price", "average buy price", "avg buy price p s", "purchase price",
        "cost price", "cost basis",
    ],
    "current_price": [
        "current price", "market price", "last price", "ltp", "price",
        "close price", "closing price", "current market price",
        # Last in the list on purpose: a statement whose only price is the
        # previous close is marked to that, but an LTP column still wins.
        "previous closing price", "previous closing",
    ],
    "invested": [
        "invested", "invested amount", "investment", "buy value", "cost value",
        "total cost", "amount invested", "total amount invested", "invested value",
    ],
    "current_value": [
        "current value", "market value", "mkt value", "current amount",
        "present value", "value", "current holding value", "holding value",
        "market amount", "current equity value",
    ],
    # Percent-oriented only, so a "Daily Change (USD)" column is never mistaken
    # for the percentage change.
    "price_change_pct": [
        "price change pct", "daily change pct", "day change pct", "days change pct",
        "change pct", "1d change pct", "todays change pct", "price ch", "price chg",
    ],
    "prev_close": ["prev close", "previous close", "prior close", "last close"],
    "asset_class": ["type", "asset class", "asset type", "instrument type", "segment", "category", "product"],
}


# Standalone currency/unit tokens that appear in export headers (e.g. the
# "(USD)" in Vested's "Current Price (USD)") and carry no matching signal.
_UNIT_TOKENS = re.compile(r"\b(usd|inr|rs|gbp|eur|aed|dollars?)\b")


def _normalize(text: str) -> str:
    """Lowercase, spell out %, drop unit words, keep only letters/digits/spaces."""
    t = text.lower().replace("%", " pct ")
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    t = _UNIT_TOKENS.sub(" ", t)
    return t.strip()


def _collapse(text: str) -> str:
    """Remove spaces too, so 'avg cost' == 'avgcost' == 'Avg Cost (USD)'."""
    return re.sub(r"\s+", "", _normalize(text))


def detect_columns(headers: list[str]) -> dict[str, str]:
    """Map each logical field to the actual header in the CSV.

    Returns a dict like {"symbol": "Ticker", "quantity": "Qty", ...}.
    Only fields that were found are included.
    """
    normalized = {_collapse(h): h for h in headers}
    mapping: dict[str, str] = {}
    for field, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            key = _collapse(alias)
            if key in normalized:
                mapping[field] = normalized[key]
                break
    return mapping


def parse_number(raw: str | None) -> float | None:
    """Parse a monetary/quantity string, tolerating $, commas, and blanks."""
    if raw is None:
        return None
    cleaned = re.sub(r"[^0-9.\-]", "", str(raw))
    if cleaned in ("", "-", ".", "-."):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


@dataclass
class Holding:
    symbol: str
    quantity: float
    avg_cost: float | None
    current_price: float | None
    invested: float | None
    current_value: float | None
    name: str | None = None
    price_change_pct: float | None = None
    prev_close: float | None = None
    asset_class: str | None = None

    def resolve(self) -> None:
        """Fill in invested / current_value from price * quantity when missing."""
        if self.invested is None and self.avg_cost is not None:
            self.invested = self.quantity * self.avg_cost
        if self.current_value is None and self.current_price is not None:
            self.current_value = self.quantity * self.current_price
        # Derive a per-share price if only the totals were given.
        if self.current_price is None and self.current_value is not None and self.quantity:
            self.current_price = self.current_value / self.quantity
        if self.avg_cost is None and self.invested is not None and self.quantity:
            self.avg_cost = self.invested / self.quantity
        # Derive today's price change % from prev close when not given directly.
        if (
            self.price_change_pct is None
            and self.prev_close
            and self.current_price is not None
        ):
            self.price_change_pct = (self.current_price - self.prev_close) / self.prev_close * 100.0

    @property
    def display_name(self) -> str:
        return self.name or self.symbol

    @property
    def pnl(self) -> float | None:
        if self.current_value is None or self.invested is None:
            return None
        return self.current_value - self.invested

    @property
    def pnl_pct(self) -> float | None:
        if self.pnl is None or not self.invested:
            return None
        return self.pnl / self.invested * 100.0


def load_holdings(path: str) -> tuple[list[Holding], dict[str, str]]:
    """Read a Vested CSV and return (holdings, detected column mapping)."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        headers = reader.fieldnames or []
        mapping = detect_columns(headers)

        # If there's no ticker column, fall back to the company/name column as
        # the identifier so exports that only carry a Name still work.
        if "symbol" not in mapping and "name" in mapping:
            mapping["symbol"] = mapping["name"]

        if "symbol" not in mapping:
            raise ValueError(
                f"Could not find a symbol/ticker column. Headers seen: {headers}"
            )
        if "quantity" not in mapping:
            raise ValueError(
                f"Could not find a quantity/shares column. Headers seen: {headers}"
            )

        holdings: list[Holding] = []
        for row in reader:
            symbol = (row.get(mapping["symbol"]) or "").strip()
            qty = parse_number(row.get(mapping["quantity"]))
            if not symbol or qty is None:
                continue  # skip totals rows / blanks
            name = (row.get(mapping.get("name", "")) or "").strip() or None
            holding = Holding(
                symbol=symbol,
                quantity=qty,
                avg_cost=parse_number(row.get(mapping.get("avg_cost", ""))),
                current_price=parse_number(row.get(mapping.get("current_price", ""))),
                invested=parse_number(row.get(mapping.get("invested", ""))),
                current_value=parse_number(row.get(mapping.get("current_value", ""))),
                name=name,
                price_change_pct=parse_number(row.get(mapping.get("price_change_pct", ""))),
                prev_close=parse_number(row.get(mapping.get("prev_close", ""))),
                asset_class=(row.get(mapping.get("asset_class", "")) or "").strip() or None,
            )
            holding.resolve()
            holdings.append(holding)

    return holdings, mapping


def summarize(holdings: list[Holding]) -> dict[str, float | None]:
    """Aggregate portfolio-level totals from a list of holdings."""
    invested = sum((h.invested or 0.0) for h in holdings)
    value = sum((h.current_value or 0.0) for h in holdings)
    pnl = value - invested
    return {
        "invested": invested,
        "value": value,
        "unrealised_pnl": pnl,
        "unrealised_pnl_pct": (pnl / invested * 100.0) if invested else None,
        "count": len(holdings),
    }
