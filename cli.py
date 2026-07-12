"""Command-line interface for the Vested portfolio tracker."""

from __future__ import annotations

import argparse
import sys

from portfolio import Holding, load_holdings


SORT_KEYS = {
    "value": lambda h: h.current_value or 0.0,
    "pnl": lambda h: h.pnl if h.pnl is not None else float("-inf"),
    "pnlpct": lambda h: h.pnl_pct if h.pnl_pct is not None else float("-inf"),
    "symbol": lambda h: h.symbol.lower(),
    "invested": lambda h: h.invested or 0.0,
}


def _money(value: float | None) -> str:
    return "-" if value is None else f"{value:,.2f}"


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value:+.2f}%"


def render_table(holdings: list[Holding], total_value: float | None) -> str:
    rows = []
    header = ["SYMBOL", "QTY", "AVG COST", "PRICE", "INVESTED", "VALUE", "P/L", "P/L %", "WEIGHT"]
    for h in holdings:
        weight = (
            f"{(h.current_value / total_value * 100):.1f}%"
            if h.current_value is not None and total_value
            else "-"
        )
        rows.append([
            h.symbol,
            f"{h.quantity:g}",
            _money(h.avg_cost),
            _money(h.current_price),
            _money(h.invested),
            _money(h.current_value),
            _money(h.pnl),
            _pct(h.pnl_pct),
            weight,
        ])

    widths = [len(c) for c in header]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def fmt(row: list[str]) -> str:
        # First column left-aligned, the rest right-aligned (numbers).
        cells = [row[0].ljust(widths[0])]
        cells += [row[i].rjust(widths[i]) for i in range(1, len(row))]
        return "  ".join(cells)

    lines = [fmt(header), "  ".join("-" * w for w in widths)]
    lines += [fmt(row) for row in rows]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Report a Vested portfolio from a holdings CSV export."
    )
    parser.add_argument("csv", help="Path to the Vested holdings CSV export.")
    parser.add_argument(
        "--sort", choices=sorted(SORT_KEYS), default="value",
        help="Sort holdings by this field (default: value).",
    )
    parser.add_argument(
        "--top", type=int, default=None,
        help="Show only the top N holdings after sorting.",
    )
    parser.add_argument(
        "--asc", action="store_true",
        help="Sort ascending instead of descending (ignored for symbol).",
    )
    args = parser.parse_args(argv)

    try:
        holdings, mapping = load_holdings(args.csv)
    except FileNotFoundError:
        print(f"error: file not found: {args.csv}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if not holdings:
        print("No holdings found in the CSV.", file=sys.stderr)
        return 1

    reverse = not args.asc and args.sort != "symbol"
    holdings.sort(key=SORT_KEYS[args.sort], reverse=reverse)

    total_invested = sum((h.invested or 0.0) for h in holdings)
    total_value = sum((h.current_value or 0.0) for h in holdings)
    total_pnl = total_value - total_invested
    total_pct = (total_pnl / total_invested * 100.0) if total_invested else None

    shown = holdings[: args.top] if args.top else holdings

    print(render_table(shown, total_value))
    print()
    detected = ", ".join(f"{k}->{v}" for k, v in mapping.items())
    print(f"Detected columns: {detected}")
    print(f"Holdings: {len(holdings)}" + (f" (showing top {len(shown)})" if args.top else ""))
    print(f"Invested : {total_invested:,.2f}")
    print(f"Value    : {total_value:,.2f}")
    print(f"P/L      : {total_pnl:+,.2f}" + (f"  ({total_pct:+.2f}%)" if total_pct is not None else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
