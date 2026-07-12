"""Flask dashboard for the Vested portfolio tracker.

Reuses portfolio.py to load holdings from a Vested CSV export, computes
portfolio totals and allocation, and renders a Wisdom-Hatch-style dashboard.

Run:
    pip install flask
    python app.py                       # uses sample_vested_holdings.csv
    python app.py --csv my_export.csv   # your own export
    python app.py --port 8000

Then open http://127.0.0.1:5000
"""

from __future__ import annotations

import argparse
import os

from flask import Flask, jsonify, render_template

from portfolio import Holding, load_holdings, summarize

# Categorical palette (light mode) from the data-viz reference palette.
# Assigned in fixed order to the largest holdings; the rest fold into "Other".
SERIES_COLORS = [
    "#2a78d6", "#1baf7a", "#eda100", "#008300",
    "#4a3aa7", "#e34948", "#e87ba4", "#eb6834",
]
OTHER_COLOR = "#898781"
MAX_SLICES = 8

app = Flask(__name__)
# CSV path is injected at startup via configure(); defaults to the sample.
app.config["CSV_PATH"] = os.path.join(os.path.dirname(__file__), "sample_vested_holdings.csv")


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
    }


def build_data() -> dict:
    """Load the configured CSV and assemble the dashboard data structure."""
    holdings, mapping = load_holdings(app.config["CSV_PATH"])
    summary = summarize(holdings)
    total_value = summary["value"] or 0.0

    rows = [_holding_dict(h, total_value) for h in holdings]
    rows.sort(key=lambda r: r["current_value"] or 0.0, reverse=True)

    # Allocation donut: largest MAX_SLICES holdings by value, remainder -> Other.
    ranked = [r for r in rows if (r["current_value"] or 0) > 0]
    allocation = []
    for i, r in enumerate(ranked[:MAX_SLICES]):
        allocation.append({
            "label": r["symbol"],
            "value": r["current_value"],
            "pct": r["weight"],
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

    return {
        "summary": summary,
        "holdings": rows,
        "allocation": allocation,
        "detected_columns": mapping,
        "source": os.path.basename(app.config["CSV_PATH"]),
        "has_price_change": any(r["price_change_pct"] is not None for r in rows),
    }


@app.route("/")
def index():
    try:
        data = build_data()
    except (FileNotFoundError, ValueError) as exc:
        return render_template("error.html", message=str(exc)), 400
    return render_template("dashboard.html", **data)


@app.route("/api/portfolio")
def api_portfolio():
    try:
        return jsonify(build_data())
    except (FileNotFoundError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400


def configure(csv_path: str) -> None:
    app.config["CSV_PATH"] = os.path.abspath(csv_path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the portfolio dashboard.")
    parser.add_argument("--csv", default=app.config["CSV_PATH"], help="Path to the Vested holdings CSV.")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()

    configure(args.csv)
    print(f"Serving portfolio from {app.config['CSV_PATH']}")
    print(f"Open http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, debug=args.debug)


if __name__ == "__main__":
    main()
