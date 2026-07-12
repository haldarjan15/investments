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
    "symbol": ["symbol", "ticker", "stock", "instrument", "scrip", "name", "company"],
    "quantity": ["quantity", "qty", "shares", "units", "holding", "holdings", "no of shares"],
    "avg_cost": [
        "avg cost", "average cost", "avg price", "average price", "buy price",
        "avg buy price", "average buy price", "purchase price", "cost price", "cost basis",
    ],
    "current_price": [
        "current price", "market price", "last price", "ltp", "price",
        "close price", "closing price", "current market price",
    ],
    "invested": [
        "invested", "invested amount", "investment", "buy value", "cost value",
        "total cost", "amount invested", "invested value",
    ],
    "current_value": [
        "current value", "market value", "mkt value", "current amount",
        "value", "current holding value", "holding value", "market amount",
    ],
}


def _normalize(text: str) -> str:
    """Lowercase and strip everything but letters/digits/spaces for matching."""
    return re.sub(r"[^a-z0-9 ]+", " ", text.lower()).strip()


def _collapse(text: str) -> str:
    """Remove spaces too, so 'avg cost' == 'avgcost' == 'avg_cost'."""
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
            holding = Holding(
                symbol=symbol,
                quantity=qty,
                avg_cost=parse_number(row.get(mapping.get("avg_cost", ""))),
                current_price=parse_number(row.get(mapping.get("current_price", ""))),
                invested=parse_number(row.get(mapping.get("invested", ""))),
                current_value=parse_number(row.get(mapping.get("current_value", ""))),
            )
            holding.resolve()
            holdings.append(holding)

    return holdings, mapping
