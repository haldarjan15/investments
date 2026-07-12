# Investments — Vested Portfolio Tracker

A small, dependency-free CLI that reads a **Vested holdings CSV export** and
reports current value, invested amount, and profit/loss per holding, plus an
overall summary.

## Usage

```bash
python cli.py sample_vested_holdings.csv
python cli.py your_vested_export.csv --sort pnl --top 10
```

Options:

| Flag      | Description                                                        |
|-----------|--------------------------------------------------------------------|
| `--sort`  | `value` (default), `pnl`, `pnlpct`, `invested`, or `symbol`        |
| `--top N` | Show only the top N holdings after sorting                         |
| `--asc`   | Sort ascending instead of descending                              |

## How the CSV is read

The importer **auto-detects columns** by matching headers against common
aliases (case-insensitive, punctuation-agnostic), so it works whether your
export calls a column `Ticker`, `Symbol`, `Avg Cost`, `Average Buy Price`, etc.

It looks for these fields:

- **symbol** (required) — ticker/stock/instrument
- **quantity** (required) — shares/units held
- **avg_cost** — average buy price per share
- **current_price** — latest market price per share
- **invested** — total invested amount (used if `avg_cost` is absent)
- **current_value** — total market value (used if `current_price` is absent)

Missing totals are derived: `invested = qty × avg_cost`,
`value = qty × current_price` (and vice-versa). Dollar signs and thousands
commas are stripped automatically.

If auto-detection misses a column, run the tool once — it prints the
`Detected columns:` mapping so you can see what matched. Then either rename the
header in your CSV or add the alias to `COLUMN_ALIASES` in `portfolio.py`.

## Privacy

Real exports are git-ignored (`*_holdings.csv`, `vested*.csv`). Only
`sample_vested_holdings.csv` is tracked. Don't commit your actual portfolio.

## Files

- `portfolio.py` — CSV import, column detection, valuation model
- `cli.py` — argparse CLI and table rendering
- `sample_vested_holdings.csv` — example export for a quick demo
