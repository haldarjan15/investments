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

# Each tab: a slug (URL), a display label, the CSV backing it, and the currency
# the CSV is denominated in. Live US quotes are only fetched for USD portfolios.
PORTFOLIOS = [
    {"slug": "me", "label": "Amit's US Portfolio", "csv": "Vested_Holdings.csv", "currency": "USD", "broker": "Vested"},
    {"slug": "amit-india", "label": "Amit's India Portfolio", "csv": "Amit_India_Holdings.csv", "currency": "INR", "broker": "Zerodha Kite"},
    {"slug": "wife", "label": "Sanchayeeta's US Portfolio", "csv": "Wife_Holdings.csv", "currency": "USD", "broker": "Vested"},
    {"slug": "wife-kite", "label": "Sanchayeeta's India Portfolio", "csv": "Wife_Kite_Holdings.csv", "currency": "INR", "broker": "Zerodha Kite"},
]
# Combined views: each aggregates a subset of portfolios into one base currency.
US_DASHBOARD = {"slug": "us-dashboard", "label": "US Dashboard"}
COMBINED = {"slug": "dashboard", "label": "My Dashboard"}
BASE_CURRENCY = "INR"  # household totals are normalised to this
FX_FALLBACK = 88.0     # used only if the live USD/INR rate can't be fetched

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


def _format_usd(value: float | None) -> str:
    if value is None:
        return "–"
    neg = value < 0
    return f"{'-' if neg else ''}${abs(value):,.2f}"


def fmt_money(value: float | None, currency: str = "USD") -> str:
    """Currency-aware money formatter used as a Jinja filter."""
    return _format_inr(value) if currency == "INR" else _format_usd(value)


def usd_inr_rate() -> tuple[float, bool]:
    """Return (rate, is_live). Falls back to a constant if the fetch fails."""
    fx = prices.get_fx("USDINR=X")
    return (fx.price, True) if fx else (FX_FALLBACK, False)


def inr_block(value: float | None, invested: float | None, currency: str = "USD") -> dict:
    """INR value + after-tax withdrawal estimate for a portfolio.

    For USD portfolios the totals are converted at the current USD/INR rate
    (`converted=True`). For INR portfolios the totals are already in rupees, so
    no conversion happens. Tax is applied only to positive gains at the LTCG
    effective rate (a simplification — actual Indian tax uses the ₹1.25L
    exemption and buy/sell-date FX for foreign shares).
    """
    value = value or 0.0
    invested = invested or 0.0

    if currency == "INR":
        rate, converted, live = 1.0, False, True
        value_inr, gain_inr = value, value - invested
    else:
        rate, live = usd_inr_rate()
        converted = True
        value_inr = value * rate
        gain_inr = (value - invested) * rate

    tax_inr = gain_inr * EFFECTIVE_TAX if gain_inr > 0 else 0.0
    after_tax_inr = value_inr - tax_inr

    return {
        "available": True,
        "converted": converted,
        "rate": rate,
        "rate_live": live,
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
app.jinja_env.filters["money"] = fmt_money


def apply_live_prices(holdings: list[Holding], currency: str = "USD") -> dict:
    """Overlay live quotes on holdings, keeping CSV quantity/avg cost.

    Returns freshness metadata for the page banner. On any failure or when
    disabled, holdings keep their CSV snapshot values. Only USD (US-listed)
    portfolios are fetched live; INR holdings (incl. mutual funds) use the
    CSV snapshot, which is the broker's last close.
    """
    meta = {"live": False, "as_of": None, "live_count": 0, "total": len(holdings), "supported": currency == "USD"}
    if not app.config["LIVE_PRICES"] or not holdings or currency != "USD":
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
    items.append({"slug": US_DASHBOARD["slug"], "label": US_DASHBOARD["label"], "href": url_for("us_dashboard_page")})
    items.append({"slug": COMBINED["slug"], "label": COMBINED["label"], "href": url_for("combined_page")})
    return items


def _holding_dict(h: Holding, total_value: float, currency: str = "USD") -> dict:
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
        "currency": currency,
        "asset_class": h.asset_class,
    }


# Ordered display buckets for separating stocks from mutual funds/ETFs.
_GROUP_ORDER = ["Stocks", "ETFs", "Mutual Funds", "Other"]


def _asset_group(asset_class: str | None) -> str:
    s = (asset_class or "").lower()
    if "mutual" in s or "fund" in s or s == "mf":
        return "Mutual Funds"
    if "etf" in s:
        return "ETFs"
    if not asset_class or "stock" in s or "equity" in s or "share" in s:
        return "Stocks"
    return "Other"


_COMBINED_ORDER = ["US Stocks", "Indian Stocks", "Mutual Funds", "Other"]


def _combined_group(row: dict) -> str:
    """Bucket a merged household holding by market + asset class."""
    if row.get("src_currency") == "USD":
        return "US Stocks"
    grp = _asset_group(row.get("asset_class"))
    if grp in ("Mutual Funds", "ETFs"):
        return "Mutual Funds"
    return "Indian Stocks"


def _build_groups(rows: list[dict], total_value: float, order: list[str], classify) -> list[dict]:
    """Split rows into ordered sections (by `classify`), each with a subtotal."""
    buckets: dict[str, list[dict]] = {}
    for r in rows:
        buckets.setdefault(classify(r), []).append(r)
    ordered = [g for g in order if g in buckets] + [g for g in buckets if g not in order]
    groups = []
    for name in ordered:
        hs = buckets[name]
        inv = sum(h["invested"] or 0.0 for h in hs)
        val = sum(h["current_value"] or 0.0 for h in hs)
        pnl = val - inv
        groups.append({
            "name": name, "holdings": hs, "invested": inv, "value": val, "pnl": pnl,
            "pnl_pct": (pnl / inv * 100.0) if inv else None,
            "weight": (val / total_value * 100.0) if total_value else None,
        })
    return groups


def _group_combined(rows: list[dict], total_value: float) -> list[dict]:
    return _build_groups(rows, total_value, _COMBINED_ORDER, _combined_group)


def _group_holdings(rows: list[dict], total_value: float) -> list[dict]:
    """Split holdings into ordered asset-class sections, each with a subtotal."""
    return _build_groups(rows, total_value, _GROUP_ORDER,
                         lambda r: _asset_group(r.get("asset_class")))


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
    currency = portfolio.get("currency", "USD")
    holdings: list[Holding] = []
    mapping: dict[str, str] = {}
    if os.path.exists(path):
        holdings, mapping = load_holdings(path)

    price_meta = apply_live_prices(holdings, currency)

    summary = summarize(holdings)
    total_value = summary["value"] or 0.0
    rows = [_holding_dict(h, total_value, currency) for h in holdings]
    rows.sort(key=lambda r: r["current_value"] or 0.0, reverse=True)

    groups = _group_holdings(rows, total_value)

    return {
        "slug": portfolio["slug"],
        "label": portfolio["label"],
        "currency": currency,
        "broker": portfolio.get("broker", ""),
        "summary": summary,
        "holdings": rows,
        "groups": groups,
        "grouped": len(groups) > 1,
        "allocation": _allocation(rows, total_value),
        "detected_columns": mapping,
        "source": portfolio["csv"],
        "exists": os.path.exists(path),
        "has_price_change": any(r["price_change_pct"] is not None for r in rows),
        "prices": price_meta,
        "inr": inr_block(summary["value"], summary["invested"], currency),
    }


def build_combined(portfolios: list[dict], base_currency: str, label: str) -> dict:
    """Merge a set of portfolios into one view, normalised to `base_currency`.

    Amounts in other currencies are converted at the current USD/INR rate so
    that totals, allocation and the consolidated table are all in one currency.
    Holdings sharing a ticker are consolidated (summed shares/cost/value).
    """
    parts = [load_portfolio(p) for p in portfolios]
    funded = [p for p in parts if p["summary"]["count"] > 0]
    rate, rate_live = usd_inr_rate()

    def to_base(amount: float | None, currency: str) -> float:
        if not amount:
            return 0.0
        if currency == base_currency:
            return amount
        if currency == "USD" and base_currency == "INR":
            return amount * rate
        if currency == "INR" and base_currency == "USD":
            return amount / rate
        return amount

    for p in parts:
        cur = p["currency"]
        p["value_base"] = to_base(p["summary"]["value"], cur)
        p["invested_base"] = to_base(p["summary"]["invested"], cur)
        p["pnl_base"] = p["value_base"] - p["invested_base"]

    grand_invested = sum(p["invested_base"] for p in parts)
    grand_value = sum(p["value_base"] for p in parts)
    grand = {
        "invested": grand_invested,
        "value": grand_value,
        "count": sum(p["summary"]["count"] for p in parts),
        "unrealised_pnl": grand_value - grand_invested,
        "unrealised_pnl_pct": ((grand_value - grand_invested) / grand_invested * 100.0) if grand_invested else None,
    }
    for p in parts:
        p["weight_pct"] = (p["value_base"] / grand_value * 100.0) if grand_value else None

    # Consolidate holdings by ticker across the portfolios, values in base currency.
    merged: dict[str, dict] = {}
    for p in parts:
        cur = p["currency"]
        for r in p["holdings"]:
            m = merged.setdefault(r["symbol"], {
                "symbol": r["symbol"], "name": r["name"], "quantity": 0.0,
                "invested_base": 0.0, "value_base": 0.0,
                "price_change_pct": r["price_change_pct"], "owners": [],
                "src_currency": cur, "asset_class": r["asset_class"],
            })
            m["quantity"] += r["quantity"] or 0.0
            m["invested_base"] += to_base(r["invested"], cur)
            m["value_base"] += to_base(r["current_value"], cur)
            m["owners"].append(p["label"])

    rows = []
    for m in merged.values():
        invested = m["invested_base"] or None
        value = m["value_base"] or None
        pnl = (value - invested) if (value is not None and invested is not None) else None
        qty = m["quantity"]
        rows.append({
            "symbol": m["symbol"],
            "name": m["name"],
            "quantity": qty,
            "avg_cost": (invested / qty) if (invested and qty) else None,
            "current_price": (value / qty) if (value and qty) else None,
            "invested": invested,
            "current_value": value,
            "pnl": pnl,
            "pnl_pct": (pnl / invested * 100.0) if (pnl is not None and invested) else None,
            "weight": (value / grand_value * 100.0) if (value and grand_value) else None,
            "price_change_pct": m["price_change_pct"],
            "owners": ", ".join(sorted(set(m["owners"]))),
            "is_m7": is_m7(m["symbol"]),
            "src_currency": m["src_currency"],
            "asset_class": m["asset_class"],
        })
    rows.sort(key=lambda r: r["current_value"] or 0.0, reverse=True)

    groups = _group_combined(rows, grand_value)

    as_of = [p["prices"]["as_of"] for p in parts if p["prices"]["as_of"]]
    price_meta = {
        "live": any(p["prices"]["live"] for p in parts),
        "as_of": max(as_of) if as_of else None,
        "live_count": sum(p["prices"]["live_count"] for p in parts),
        "total": sum(p["prices"]["total"] for p in parts),
    }

    return {
        "label": label,
        "grand": grand,
        "currency": base_currency,
        "fx_rate": rate,
        "fx_live": rate_live,
        "has_conversion": any(p["currency"] != base_currency for p in parts),
        "parts": parts,
        "funded_count": len(funded),
        "holdings": rows,
        "groups": groups,
        "grouped": len(groups) > 1,
        "allocation": _allocation(rows, grand_value),
        "has_price_change": any(r["price_change_pct"] is not None for r in rows),
        "multi_owner": any(len(set(m["owners"])) > 1 for m in merged.values()),
        "prices": price_meta,
        "inr": inr_block(grand_value, grand_invested, base_currency),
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
    data = build_combined(PORTFOLIOS, BASE_CURRENCY, COMBINED["label"])
    return render_template("combined.html", nav=_nav(COMBINED["slug"]), active=COMBINED["slug"], **data)


@app.route("/us-dashboard")
def us_dashboard_page():
    us = [p for p in PORTFOLIOS if p.get("currency") == "USD"]
    data = build_combined(us, "USD", US_DASHBOARD["label"])
    return render_template("combined.html", nav=_nav(US_DASHBOARD["slug"]), active=US_DASHBOARD["slug"], **data)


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
    return jsonify(build_combined(PORTFOLIOS, BASE_CURRENCY, COMBINED["label"]))


@app.route("/api/us-dashboard")
def api_us_dashboard():
    us = [p for p in PORTFOLIOS if p.get("currency") == "USD"]
    return jsonify(build_combined(us, "USD", US_DASHBOARD["label"]))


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
