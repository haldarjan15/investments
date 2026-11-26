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
import json
import math
import os
import shutil
import tempfile
from datetime import date, datetime

from flask import Flask, jsonify, redirect, render_template, request, send_from_directory, url_for

import pdf_import
import analyser
import expenses
import prices
from pdf_import import PdfImportError
from portfolio import Holding, load_holdings, summarize

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BACKUP_DIR = os.path.join(BASE_DIR, "backups")
CASH_BALANCES_PATH = os.path.join(BASE_DIR, "cash_balances.json")
EXPENSES_PATH = os.path.join(BASE_DIR, "expenses.json")
CATEGORIES_PATH = os.path.join(BASE_DIR, "categories.json")
CATEGORY_AMOUNTS_PATH = os.path.join(BASE_DIR, "category_amounts.json")
EXPENSES_REPORT_PATH = os.path.join(BASE_DIR, "Expence.MD")
MAX_UPLOAD_MB = 20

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
EXPENSES = {"slug": "expenses", "label": "Expense Tracker"}
BASE_CURRENCY = "INR"  # household totals are normalised to this
FX_FALLBACK = 88.0     # used only if the live USD/INR rate can't be fetched

# Categorical palette (light mode) from the data-viz reference palette.
SERIES_COLORS = [
    "#2a78d6", "#1baf7a", "#eda100", "#008300",
    "#4a3aa7", "#e34948", "#e87ba4", "#eb6834",
]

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
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024  # cap PDF uploads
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


def _upload_target(portfolio: dict) -> dict:
    """The subset of a portfolio config the upload form needs."""
    return {"slug": portfolio["slug"], "label": portfolio["label"], "currency": portfolio["currency"]}


def _cash_balances() -> dict[str, float]:
    """Read manually maintained cash balances, defaulting missing accounts to zero."""
    if not os.path.exists(CASH_BALANCES_PATH):
        return {}
    with open(CASH_BALANCES_PATH, encoding="utf-8") as fh:
        balances = json.load(fh)
    if not isinstance(balances, dict):
        raise ValueError("Cash balance data must be a JSON object.")
    return {
        slug: float(amount)
        for slug, amount in balances.items()
        if _find_portfolio(slug)
        and _find_portfolio(slug).get("currency") == "USD"
        and isinstance(amount, (int, float))
        and not isinstance(amount, bool)
        and math.isfinite(amount)
        and amount >= 0
    }


def _save_cash_balance(slug: str, amount: float) -> None:
    balances = _cash_balances()
    balances[slug] = amount
    fd, tmp = tempfile.mkstemp(dir=BASE_DIR, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(balances, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, CASH_BALANCES_PATH)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _nav(active: str) -> list[dict]:
    """Build the tab list shared by every page."""
    items = [{"slug": "analyser", "label": "Analyser", "href": url_for("analyser_page")}]
    items += [
        {"slug": p["slug"], "label": p["label"], "href": url_for("portfolio_page", slug=p["slug"])}
        for p in PORTFOLIOS
    ]
    items.append({"slug": US_DASHBOARD["slug"], "label": US_DASHBOARD["label"], "href": url_for("us_dashboard_page")})
    items.append({"slug": COMBINED["slug"], "label": COMBINED["label"], "href": url_for("combined_page")})
    items.append({"slug": EXPENSES["slug"], "label": EXPENSES["label"], "href": url_for("expenses_page")})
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
    """Display every holding with its percentage share of the total."""
    ranked = sorted(
        [r for r in rows if (r["current_value"] or 0) > 0],
        key=lambda r: r["current_value"],
        reverse=True,
    )
    return [{
        "label": r["symbol"],
        "value": r["current_value"],
        "pct": (r["current_value"] / total_value * 100.0) if total_value else None,
        "color": _series_color(i),
    } for i, r in enumerate(ranked)]


def _series_color(i: int) -> str:
    """Palette colour for the first slices, then distinct golden-angle hues so
    every holding gets its own slice colour instead of repeating the palette."""
    if i < len(SERIES_COLORS):
        return SERIES_COLORS[i]
    hue = (i * 137.508) % 360
    return f"hsl({hue:.0f}, 55%, 52%)"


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
        "available_cash": _cash_balances().get(portfolio["slug"], 0.0),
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
        "available_cash": sum(p["available_cash"] for p in parts) if base_currency == "USD" else 0.0,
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


@app.route("/service-worker.js")
def service_worker():
    # Served from the root (not /static/) so its default scope covers the
    # whole app instead of just the static folder.
    resp = send_from_directory(os.path.join(BASE_DIR, "static"), "service-worker.js")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/p/<slug>")
def portfolio_page(slug: str):
    portfolio = _find_portfolio(slug)
    if portfolio is None:
        return render_template("error.html", message=f"Unknown portfolio: {slug}", nav=_nav("")), 404
    try:
        data = load_portfolio(portfolio)
    except ValueError as exc:
        return render_template("error.html", message=str(exc), nav=_nav(slug)), 400
    return render_template(
        "dashboard.html", nav=_nav(slug), active=slug,
        upload_targets=[_upload_target(portfolio)],
        imported=request.args.get("imported", type=int),
        **data,
    )


@app.route("/cash/<slug>", methods=["POST"])
def update_cash_balance(slug: str):
    portfolio = _find_portfolio(slug)
    if portfolio is None or portfolio.get("currency") != "USD":
        return render_template("error.html", message="Cash balances are only available for US portfolios.", nav=_nav("")), 404

    try:
        amount = float(request.form.get("amount", ""))
    except ValueError:
        amount = float("nan")
    if not math.isfinite(amount) or amount < 0:
        return render_template(
            "error.html", nav=_nav(slug), title="Invalid cash balance",
            message="Enter a non-negative cash balance in USD.",
            back=url_for("portfolio_page", slug=slug), back_label="Back",
        ), 400

    return_to = request.form.get("return_to")
    try:
        _save_cash_balance(slug, amount)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return render_template(
            "error.html", nav=_nav(slug), title="Couldn't save cash balance",
            message=str(exc), back=url_for("portfolio_page", slug=slug), back_label="Back",
        ), 500

    if return_to == url_for("us_dashboard_page"):
        return redirect(url_for("us_dashboard_page"))
    return redirect(url_for("portfolio_page", slug=slug))


@app.route("/dashboard")
def combined_page():
    # No upload box here: every holding on this page belongs to one of the
    # portfolio tabs, so imports happen there.
    data = build_combined(PORTFOLIOS, BASE_CURRENCY, COMBINED["label"])
    return render_template("combined.html", nav=_nav(COMBINED["slug"]), active=COMBINED["slug"], **data)


@app.route("/us-dashboard")
def us_dashboard_page():
    us = [p for p in PORTFOLIOS if p.get("currency") == "USD"]
    data = build_combined(us, "USD", US_DASHBOARD["label"])
    return render_template(
        "combined.html", nav=_nav(US_DASHBOARD["slug"]), active=US_DASHBOARD["slug"],
        upload_targets=[_upload_target(p) for p in us],
        **data,
    )


@app.route("/analyser")
def analyser_page():
    """Render explainable buy/sell signals for a watchlist of US tickers."""
    requested = request.args.get("tickers", "").strip()
    if requested:
        tickers = [item for item in requested.split(",") if item.strip()]
    else:
        tickers = []
        for portfolio in PORTFOLIOS:
            if portfolio.get("currency") != "USD":
                continue
            path = _csv_path(portfolio)
            if os.path.exists(path):
                try:
                    holdings, _ = load_holdings(path)
                    tickers.extend(h.symbol for h in holdings)
                except ValueError:
                    continue
        if not tickers:
            tickers = analyser.DEFAULT_TICKERS.split(",")
    if request.args.get("refresh") == "1":
        analyser.clear_cache()
    data = analyser.analyse(tickers)
    return render_template("analyser.html", nav=_nav("analyser"), active="analyser", **data)


# --------------------------------------------------------------------------- #
# Expense tracker
# --------------------------------------------------------------------------- #

def _update_expense_report() -> None:
    """Refresh the Markdown copy. The expense itself is already saved, so a
    locked or unwritable report is only logged; the next change rewrites it."""
    try:
        expenses.write_report(EXPENSES_PATH, EXPENSES_REPORT_PATH, _format_inr)
    except (OSError, ValueError, KeyError) as exc:
        app.logger.warning("Couldn't update %s: %s", os.path.basename(EXPENSES_REPORT_PATH), exc)


def _expense_failure(exc: Exception):
    return render_template(
        "error.html", nav=_nav(EXPENSES["slug"]), title="Couldn't load or save expenses",
        message=f"{getattr(exc, 'source', os.path.basename(EXPENSES_PATH))}: {exc}",
        back=url_for("index"), back_label="Back",
    ), 500


def _render_expenses(month: str, form: dict | None = None, error: str = ""):
    today = date.today()
    try:
        first = date.fromisoformat(f"{month}-01")
        month = max(first, expenses.MIN_DATE).isoformat()[:7]
    except ValueError:
        month = today.isoformat()[:7]
    # Empty-form defaults; on a rejected submit, keep what was typed.
    fields = {"date": today.isoformat(), "category": "", "description": "", "amount": ""}
    fields.update(form or {})
    try:
        names = expenses.load_categories(CATEGORIES_PATH)
        rows = expenses.load(EXPENSES_PATH)
        saved = expenses.load_category_amounts(CATEGORY_AMOUNTS_PATH)
        data = expenses.summarize_month(rows, month, today, extra_months=saved)
        # Stable sort: newest first within the ordinary expenses.
        data["entries"].sort(key=lambda r: expenses.last_position(r["category"]))
        data["categories"] = expenses.category_rows(
            rows, expenses.carry_over(saved, month, today, names), month)
    except (OSError, ValueError) as exc:
        return _expense_failure(exc)
    return render_template(
        "expenses.html", nav=_nav(EXPENSES["slug"]), active=EXPENSES["slug"],
        label=EXPENSES["label"], category_options=names, max_category=expenses.MAX_CATEGORY,
        max_description=expenses.MAX_DESCRIPTION, form=fields, error=error,
        today_label=expenses.month_label(today.isoformat()[:7]), **data,
    ), 400 if error else 200


@app.route("/expenses")
def expenses_page():
    return _render_expenses(request.args.get("month", ""))


@app.route("/expenses", methods=["POST"])
def add_expense():
    # Goes to the By Category row; only Paid puts anything in the expenses.
    try:
        names = expenses.load_categories(CATEGORIES_PATH)
        record = expenses.validate(request.form, names)
        expenses.add_to_category(EXPENSES_PATH, CATEGORY_AMOUNTS_PATH, names, record)
    except expenses.ExpenseError as exc:
        return _render_expenses((request.form.get("date") or "")[:7], request.form.to_dict(), str(exc))
    except (OSError, ValueError) as exc:
        return _expense_failure(exc)
    return redirect(url_for("expenses_page", month=record["date"][:7]))


@app.route("/expenses/<expense_id>/description", methods=["POST"])
def edit_expense_description(expense_id: str):
    try:
        updated = expenses.set_description(EXPENSES_PATH, expense_id, request.form.get("description"))
    except expenses.ExpenseError as exc:
        return _render_expenses(request.form.get("month", ""), error=str(exc))
    except (OSError, ValueError) as exc:
        return _expense_failure(exc)
    _update_expense_report()
    return redirect(url_for("expenses_page", month=updated["date"][:7], _anchor="expenses"))


@app.route("/expenses/<expense_id>/delete", methods=["POST"])
def delete_expense(expense_id: str):
    try:
        removed = expenses.delete(EXPENSES_PATH, expense_id)
    except (OSError, ValueError) as exc:
        return _expense_failure(exc)
    _update_expense_report()
    return redirect(url_for("expenses_page", month=removed["date"][:7] if removed else None))


def _change_category(change, *args):
    """Apply one By Category change for the posted month and category."""
    month, name = request.form.get("month", ""), request.form.get("category", "")
    try:
        names = expenses.load_categories(CATEGORIES_PATH)
        change(EXPENSES_PATH, CATEGORY_AMOUNTS_PATH, names, month, name, *args)
    except expenses.ExpenseError as exc:
        return _render_expenses(month, error=str(exc))
    except (OSError, ValueError) as exc:
        return _expense_failure(exc)
    return redirect(url_for("expenses_page", month=month, _anchor="by-category"))


@app.route("/expenses/category/amount", methods=["POST"])
def edit_category_amount():
    try:
        amount = expenses.parse_amount(request.form.get("amount"))
    except expenses.ExpenseError as exc:
        return _render_expenses(request.form.get("month", ""), error=str(exc))
    include_paid = request.form.get("view") == "predicted"
    response = _change_category(expenses.set_category_amount, amount, include_paid)
    if include_paid:
        _update_expense_report()
    return response


@app.route("/expenses/category/remove", methods=["POST"])
def remove_category():
    return _change_category(expenses.remove_category)


@app.route("/expenses/category/paid", methods=["POST"])
def mark_category_paid():
    response = _change_category(expenses.mark_paid, date.today())
    _update_expense_report()
    return response


def _change_category_list(change, *args):
    """Apply one change to the list of categories."""
    month = request.form.get("month", "")
    try:
        change(*args)
    except expenses.ExpenseError as exc:
        return _render_expenses(month, error=str(exc))
    except (OSError, ValueError) as exc:
        return _expense_failure(exc)
    return redirect(url_for("expenses_page", month=month, _anchor="manage-categories"))


@app.route("/expenses/categories/add", methods=["POST"])
def add_category():
    return _change_category_list(expenses.add_category, CATEGORIES_PATH, request.form.get("name"))


@app.route("/expenses/categories/rename", methods=["POST"])
def rename_category():
    response = _change_category_list(
        expenses.rename_category, EXPENSES_PATH, CATEGORY_AMOUNTS_PATH, CATEGORIES_PATH,
        request.form.get("category", ""), request.form.get("name"))
    _update_expense_report()
    return response


@app.route("/expenses/categories/remove", methods=["POST"])
def delete_category():
    return _change_category_list(
        expenses.delete_category, EXPENSES_PATH, CATEGORY_AMOUNTS_PATH, CATEGORIES_PATH,
        request.form.get("category", ""))


# --------------------------------------------------------------------------- #
# PDF import
#
# Two steps on purpose: /import only parses and shows what it found, /import/confirm
# is the one that touches disk. Nothing is written until you've seen the rows.
# The parsed CSV rides between the two in a hidden form field, so what you approve
# is byte-for-byte what gets saved — no temp files or session state in between.
# --------------------------------------------------------------------------- #

def _import_error(message: str, back: str, status: int = 400):
    return render_template(
        "error.html", nav=_nav(""), title="Couldn't import that PDF",
        message=message, back=back, back_label="Back",
    ), status


def _write_csv(path: str, text: str) -> str:
    """Back up the current CSV, then replace it atomically. Returns backup path."""
    backup = ""
    if os.path.exists(path):
        os.makedirs(BACKUP_DIR, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        name, ext = os.path.splitext(os.path.basename(path))
        backup = os.path.join(BACKUP_DIR, f"{name}.{stamp}{ext}")
        shutil.copy2(path, backup)

    # Write beside the target so os.replace stays on one filesystem, keeping the
    # swap atomic — a crash mid-write can't leave a half-written portfolio.
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return backup


@app.route("/import", methods=["POST"])
def import_pdf():
    """Parse an uploaded broker statement and show it for review."""
    back = request.form.get("return_to") or url_for("index")
    portfolio = _find_portfolio((request.form.get("target") or "").strip())
    if portfolio is None:
        return _import_error("Pick which portfolio to import into.", back)

    upload = request.files.get("statement")
    if not upload or not upload.filename:
        return _import_error("Choose a PDF file to upload.", back)
    if not upload.filename.lower().endswith(".pdf"):
        return _import_error(f"“{upload.filename}” isn't a PDF. Export the statement as PDF and try again.", back)

    try:
        result = pdf_import.parse_pdf(upload.read(), password=request.form.get("password") or None)
    except PdfImportError as exc:
        return _import_error(str(exc), back)

    currency = portfolio["currency"]
    summary = summarize(result.holdings)
    rows = [_holding_dict(h, summary["value"] or 0.0, currency) for h in result.holdings]
    rows.sort(key=lambda r: r["current_value"] or 0.0, reverse=True)

    return render_template(
        "import_preview.html",
        nav=_nav(portfolio["slug"]),
        active=portfolio["slug"],
        target=_upload_target(portfolio),
        source_file=upload.filename,
        result=result,
        summary=summary,
        holdings=rows,
        currency=currency,
        csv_text=pdf_import.to_csv_text(result.holdings, currency),
        replaces=portfolio["csv"],
        return_to=back,
    )


@app.route("/import/confirm", methods=["POST"])
def import_confirm():
    """Save the reviewed rows over the target portfolio's CSV."""
    back = request.form.get("return_to") or url_for("index")
    portfolio = _find_portfolio((request.form.get("target") or "").strip())
    if portfolio is None:
        return _import_error("Unknown portfolio — nothing was changed.", back)

    csv_text = request.form.get("csv_text") or ""
    if not csv_text.strip():
        return _import_error("Nothing to import — the reviewed rows were empty.", back)

    path = _csv_path(portfolio)

    # Parse it once more before overwriting, so a CSV the dashboard can't read
    # never replaces one it can.
    fd, probe = tempfile.mkstemp(suffix=".csv")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(csv_text)
        holdings, _ = load_holdings(probe)
    except ValueError as exc:
        return _import_error(f"The reviewed rows didn't validate: {exc}", back)
    finally:
        os.remove(probe)

    if not holdings:
        return _import_error("Nothing to import — no holdings in the reviewed rows.", back)

    _write_csv(path, csv_text)
    return redirect(url_for("portfolio_page", slug=portfolio["slug"], imported=len(holdings)))


@app.errorhandler(413)
def upload_too_large(_exc):
    return _import_error(
        f"That file is larger than {MAX_UPLOAD_MB} MB. Broker statements are normally "
        "well under this — check you picked the right file.",
        url_for("index"), status=413,
    )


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
    parser.add_argument("--lan", action="store_true", help="Allow phones on the local network to connect")
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--no-live", action="store_true", help="Use CSV snapshot prices, don't fetch live quotes.")
    args = parser.parse_args()

    app.config["LIVE_PRICES"] = not args.no_live
    print(f"Live prices: {'on (Yahoo)' if app.config['LIVE_PRICES'] else 'off (CSV snapshot)'}")
    _update_expense_report()
    print("Portfolios:")
    for p in PORTFOLIOS:
        exists = "ok" if os.path.exists(_csv_path(p)) else "missing"
        print(f"  {p['label']:20s} -> {p['csv']} ({exists})")
    host = "0.0.0.0" if args.lan else args.host
    print(f"Open http://{host}:{args.port}")
    app.run(host=host, port=args.port, debug=args.debug)


if __name__ == "__main__":
    main()
