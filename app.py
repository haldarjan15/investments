"""Flask dashboard for Vested portfolios.

Serves multiple named portfolios as tabs plus a combined "My Dashboard"
household view. Each portfolio is backed by a Vested holdings CSV; the
importer (portfolio.py) is shared with the CLI.

Run:
    pip install flask
    python app.py                 # http://127.0.0.1:5000
    python app.py --port 8000

Tabs are configured in PORTFOLIOS below — point each at a CSV export.
"""

from __future__ import annotations

import argparse
import os
from datetime import datetime

from flask import Flask, jsonify, redirect, render_template, url_for

import prices
from portfolio import Holding, load_holdings, summarize

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Each tab: a slug (URL), a display label, and the CSV backing it.
PORTFOLIOS = [
    {"slug": "me", "label": "My Portfolio", "csv": "Vested_Holdings.csv"},
    {"slug": "wife", "label": "My Wife Portfolio", "csv": "Wife_Holdings.csv"},
]
COMBINED = {"slug": "dashboard", "label": "My Dashboard"}

# Categorical palette (light mode) from the data-viz reference palette.
SERIES_COLORS = [
    "#2a78d6", "#1baf7a", "#eda100", "#008300",
    "#4a3aa7", "#e34948", "#e87ba4", "#eb6834",
]
OTHER_COLOR = "#898781"
MAX_SLICES = 8

# "Magnificent Seven" mega-cap tech stocks, highlighted in the holdings tables.
M7_TICKERS = {"AAPL", "MSFT", "GOOGL", "GOOG", "AMZN", "NVDA", "META", "TSLA"}


def is_m7(symbol: str) -> bool:
    return symbol.strip().upper() in M7_TICKERS


# India capital-gains assumption for the withdrawal estimate: long-term (>24mo)
# equity at 12.5% + 4% health & education cess. Tax applies to GAINS only.
LTCG_RATE = 0.125
CESS = 0.04
EFFECTIVE_TAX = LTCG_RATE * (1 + CESS)  # ~0.13
TAX_LABEL = "12.5% LTCG + 4% cess"


def _format_inr(value: float | None) -> str:
    """Format a number with Indian digit grouping and a ₹ sign."""
    if value is None:
        return "–"
    neg = value < 0
    whole, dec = f"{abs(value):.2f}".split(".")
    if len(whole) > 3:
        last3, rest = whole[-3:], whole[:-3]
        groups = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        whole = ",".join(groups) + "," + last3
    return f"{'-' if neg else ''}₹{whole}.{dec}"


def _inr_short(value: float | None) -> str:
    """Compact crore/lakh label for readability."""
    if value is None:
        return ""
    if abs(value) >= 1e7:
        return f"₹{value / 1e7:.2f} Cr"
    if abs(value) >= 1e5:
        return f"₹{value / 1e5:.2f} L"
    return _format_inr(value)


def inr_block(value_usd: float | None, invested_usd: float | None) -> dict:
    """Convert a portfolio's USD totals to INR and estimate after-tax withdrawal.

    Tax is applied only to positive gains, at the LTCG effective rate. Uses the
    current FX rate for both value and gains (a simplification — actual Indian
    tax uses INR gains at buy/sell-date rates).
    """
    fx = prices.get_fx("USDINR=X")
    rate = fx.price if fx else None
    value_usd = value_usd or 0.0
    invested_usd = invested_usd or 0.0
    gain_usd = value_usd - invested_usd

    if rate is None:
        return {"available": False, "rate": None}

    value_inr = value_usd * rate
    gain_inr = gain_usd * rate
    tax_inr = gain_inr * EFFECTIVE_TAX if gain_inr > 0 else 0.0
    after_tax_inr = value_inr - tax_inr

    return {
        "available": True,
        "rate": rate,
        "value_inr": value_inr,
        "value_fmt": _format_inr(value_inr),
        "value_short": _inr_short(value_inr),
        "gain_inr": gain_inr,
        "tax_inr": tax_inr,
        "tax_fmt": _format_inr(tax_inr),
        "after_tax_inr": after_tax_inr,
        "after_tax_fmt": _format_inr(after_tax_inr),
        "after_tax_short": _inr_short(after_tax_inr),
        "tax_label": TAX_LABEL,
    }

app = Flask(__name__)
app.config["LIVE_PRICES"] = True  # override current prices with live Yahoo quotes


def apply_live_prices(holdings: list[Holding]) -> dict:
    """Overlay live quotes on holdings, keeping CSV quantity/avg cost.

    Returns freshness metadata for the page banner. On any failure or when
    disabled, holdings keep their CSV snapshot values.
    """
    meta = {"live": False, "as_of": None, "live_count": 0, "total": len(holdings)}
    if not app.config["LIVE_PRICES"] or not holdings:
        return meta

    quotes = prices.get_quotes([h.symbol for h in holdings])
    for h in holdings:
        q = quotes.get(h.symbol.strip().upper())
        if not q:
            continue
        h.current_price = q.price
        h.current_value = h.quantity * q.price
        if q.change_pct is not None:
            h.price_change_pct = q.change_pct
        meta["live_count"] += 1

    ts = prices.newest_fetch_time([h.symbol for h in holdings])
    meta["live"] = meta["live_count"] > 0
    meta["as_of"] = datetime.fromtimestamp(ts).strftime("%d %b %Y, %H:%M") if ts else None
    return meta


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _csv_path(portfolio: dict) -> str:
    return os.path.join(BASE_DIR, portfolio["csv"])


def _find_portfolio(slug: str) -> dict | None:
    return next((p for p in PORTFOLIOS if p["slug"] == slug), None)


def _nav(active: str) -> list[dict]:
    """Build the tab list shared by every page."""
    items = [
        {"slug": p["slug"], "label": p["label"], "href": url_for("portfolio_page", slug=p["slug"])}
        for p in PORTFOLIOS
    ]
    items.append({"slug": COMBINED["slug"], "label": COMBINED["label"], "href": url_for("combined_page")})
    return items


def _holding_dict(h: Holding, total_value: float) -> dict:
    weight = (h.current_value / total_value * 100.0) if h.current_value and total_value else None
    return {
        "symbol": h.symbol,
        "name": h.display_name,
        "quantity": h.quantity,
        "avg_cost": h.avg_cost,
        "current_price": h.current_price,
        "invested": h.invested,
        "current_value": h.current_value,
        "pnl": h.pnl,
        "pnl_pct": h.pnl_pct,
        "weight": weight,
        "price_change_pct": h.price_change_pct,
        "is_m7": is_m7(h.symbol),
    }


def _allocation(rows: list[dict], total_value: float) -> list[dict]:
    """Top MAX_SLICES holdings by value; the remainder folds into 'Other'."""
    ranked = sorted(
        [r for r in rows if (r["current_value"] or 0) > 0],
        key=lambda r: r["current_value"],
        reverse=True,
    )
    allocation = []
    for i, r in enumerate(ranked[:MAX_SLICES]):
        allocation.append({
            "label": r["symbol"],
            "value": r["current_value"],
            "pct": (r["current_value"] / total_value * 100.0) if total_value else None,
            "color": SERIES_COLORS[i],
        })
    rest = ranked[MAX_SLICES:]
    if rest:
        rest_value = sum(r["current_value"] for r in rest)
        allocation.append({
            "label": f"Other ({len(rest)})",
            "value": rest_value,
            "pct": (rest_value / total_value * 100.0) if total_value else None,
            "color": OTHER_COLOR,
        })
    return allocation


def load_portfolio(portfolio: dict) -> dict:
    """Load one portfolio's CSV into the dashboard data structure.

    Missing file or no rows yields an empty (but valid) structure so the tab
    still renders with an empty state instead of erroring.
    """
    path = _csv_path(portfolio)
    holdings: list[Holding] = []
    mapping: dict[str, str] = {}
    if os.path.exists(path):
        holdings, mapping = load_holdings(path)

    price_meta = apply_live_prices(holdings)

    summary = summarize(holdings)
    total_value = summary["value"] or 0.0
    rows = [_holding_dict(h, total_value) for h in holdings]
    rows.sort(key=lambda r: r["current_value"] or 0.0, reverse=True)

    return {
        "slug": portfolio["slug"],
        "label": portfolio["label"],
        "summary": summary,
        "holdings": rows,
        "allocation": _allocation(rows, total_value),
        "detected_columns": mapping,
        "source": portfolio["csv"],
        "exists": os.path.exists(path),
        "has_price_change": any(r["price_change_pct"] is not None for r in rows),
        "prices": price_meta,
        "inr": inr_block(summary["value"], summary["invested"]),
    }


def build_combined() -> dict:
    """Merge every configured portfolio into a household view.

    Holdings sharing a ticker are consolidated (summed shares/cost/value).
    """
    parts = [load_portfolio(p) for p in PORTFOLIOS]
    funded = [p for p in parts if p["summary"]["count"] > 0]

    grand = {
        "invested": sum(p["summary"]["invested"] or 0.0 for p in parts),
        "value": sum(p["summary"]["value"] or 0.0 for p in parts),
        "count": sum(p["summary"]["count"] for p in parts),
    }
    grand["unrealised_pnl"] = grand["value"] - grand["invested"]
    grand["unrealised_pnl_pct"] = (
        grand["unrealised_pnl"] / grand["invested"] * 100.0 if grand["invested"] else None
    )

    # Consolidate holdings by ticker across all portfolios.
    merged: dict[str, dict] = {}
    for p in parts:
        for r in p["holdings"]:
            m = merged.setdefault(r["symbol"], {
                "symbol": r["symbol"], "name": r["name"],
                "quantity": 0.0, "invested": 0.0, "current_value": 0.0,
                "current_price": r["current_price"], "price_change_pct": r["price_change_pct"],
                "owners": [],
            })
            m["quantity"] += r["quantity"] or 0.0
            m["invested"] += r["invested"] or 0.0
            m["current_value"] += r["current_value"] or 0.0
            m["owners"].append(p["label"])

    total_value = grand["value"]
    rows = []
    for m in merged.values():
        invested = m["invested"] or None
        value = m["current_value"] or None
        pnl = (value - invested) if (value is not None and invested is not None) else None
        rows.append({
            "symbol": m["symbol"],
            "name": m["name"],
            "quantity": m["quantity"],
            "avg_cost": (invested / m["quantity"]) if (invested and m["quantity"]) else None,
            "current_price": m["current_price"],
            "invested": invested,
            "current_value": value,
            "pnl": pnl,
            "pnl_pct": (pnl / invested * 100.0) if (pnl is not None and invested) else None,
            "weight": (value / total_value * 100.0) if (value and total_value) else None,
            "price_change_pct": m["price_change_pct"],
            "owners": ", ".join(sorted(set(m["owners"]))),
            "is_m7": is_m7(m["symbol"]),
        })
    rows.sort(key=lambda r: r["current_value"] or 0.0, reverse=True)

    as_of = [p["prices"]["as_of"] for p in parts if p["prices"]["as_of"]]
    price_meta = {
        "live": any(p["prices"]["live"] for p in parts),
        "as_of": max(as_of) if as_of else None,
        "live_count": sum(p["prices"]["live_count"] for p in parts),
        "total": sum(p["prices"]["total"] for p in parts),
    }

    return {
        "grand": grand,
        "parts": parts,
        "funded_count": len(funded),
        "holdings": rows,
        "allocation": _allocation(rows, total_value),
        "has_price_change": any(r["price_change_pct"] is not None for r in rows),
        "multi_owner": any(len(set(m["owners"])) > 1 for m in merged.values()),
        "prices": price_meta,
        "inr": inr_block(grand["value"], grand["invested"]),
    }


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #

@app.route("/")
def index():
    return redirect(url_for("portfolio_page", slug=PORTFOLIOS[0]["slug"]))


@app.route("/p/<slug>")
def portfolio_page(slug: str):
    portfolio = _find_portfolio(slug)
    if portfolio is None:
        return render_template("error.html", message=f"Unknown portfolio: {slug}", nav=_nav("")), 404
    try:
        data = load_portfolio(portfolio)
    except ValueError as exc:
        return render_template("error.html", message=str(exc), nav=_nav(slug)), 400
    return render_template("dashboard.html", nav=_nav(slug), active=slug, **data)


@app.route("/dashboard")
def combined_page():
    data = build_combined()
    return render_template("combined.html", nav=_nav(COMBINED["slug"]), active=COMBINED["slug"], **data)


@app.route("/api/portfolio/<slug>")
def api_portfolio(slug: str):
    portfolio = _find_portfolio(slug)
    if portfolio is None:
        return jsonify({"error": f"Unknown portfolio: {slug}"}), 404
    try:
        return jsonify(load_portfolio(portfolio))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/dashboard")
def api_dashboard():
    return jsonify(build_combined())


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the portfolio dashboard.")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--no-live", action="store_true", help="Use CSV snapshot prices, don't fetch live quotes.")
    args = parser.parse_args()

    app.config["LIVE_PRICES"] = not args.no_live
    print(f"Live prices: {'on (Yahoo)' if app.config['LIVE_PRICES'] else 'off (CSV snapshot)'}")
    print("Portfolios:")
    for p in PORTFOLIOS:
        exists = "ok" if os.path.exists(_csv_path(p)) else "missing"
        print(f"  {p['label']:20s} -> {p['csv']} ({exists})")
    print(f"Open http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, debug=args.debug)


if __name__ == "__main__":
    main()
