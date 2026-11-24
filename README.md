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

## Using it on your phone (install as an app)

The dashboard is a PWA (progressive web app), so it can be installed on a
phone's home screen with its own icon, no APK or app store needed:

1. Run `start.bat` (or `python app.py --lan`) on the PC that will host it.
   `--lan` binds to your machine's local network address instead of just
   `127.0.0.1`, so phones on the same WiFi can reach it — `start.bat` now
   prints that address, e.g. `http://192.168.1.23:5000`.
2. On the phone, open that address in Chrome (Android) or Safari (iPhone),
   on the same WiFi network.
3. Chrome: menu (⋮) → **Add to Home screen**. Safari: share icon → **Add to
   Home Screen**. It installs with the ₹ icon and opens full-screen, no
   browser chrome.

Because it's binding to your LAN, anyone on the same WiFi could reach it too
— fine on a home network, but don't run `--lan` on shared/public WiFi. There's
no login, so treat network access as the only barrier.

## Importing a PDF statement

Brokers hand out holdings and P&L statements as PDFs, so every portfolio tab in
the dashboard has an **Import from a PDF statement** box. The US Dashboard has
one too, with a picker for which US portfolio to import into.

1. Pick the statement PDF. If it's password protected — Indian broker and CAS
   statements usually are — put the password in the optional field.
2. **Review** the parsed holdings. Nothing is written yet: the page shows every
   row it found, the totals, and anything worth a second look (a column it
   couldn't identify, rows it skipped, or a position whose printed P&L doesn't
   match quantity × prices, which is the tell-tale of a mis-read column).
3. **Import** replaces that tab's CSV. The previous file is copied to
   `backups/<Name>.<timestamp>.csv` first, so an import is always undoable by
   copying the backup back over the original.

Columns are recognised by the same alias matching the CSV importer uses, so any
header wording that works in a CSV works in a PDF. Three layouts are handled:

- **Ruled tables** — the straightforward case.
- **Column positions** — a spreadsheet printed wider than the page, where the
  remaining columns continue on the next page and long values overflow into
  their neighbours. Zerodha's holdings statement does both; columns are worked
  out from where words sit rather than from the extracted text, which interleaves
  overlapping cells into nonsense. Pages are stitched back together side by side,
  and a statement that lists equity, then funds, then a combined section is
  de-duplicated.
- **Flowing text** — the header line fixes the column order and each row is read
  as "label, then N figures".

Scanned/image PDFs won't work; the text has to be selectable. Where a fund's name
is wider than its column, the tail is painted over the next cell and can't be
recovered — the name comes through truncated, so check it on the review page.

## US cash balances

The US portfolio tabs let you enter each Vested account's available USD cash.
The US Dashboard shows the combined balance and the per-account breakdown.
Balances are manually maintained in the local, git-ignored
`cash_balances.json` file; they are not included in Vested holdings exports.

## Expense tracker

The **Expense Tracker** tab (last in the list) records household spending in
rupees: date, category, description and amount. Pick a month to see its total, a
category breakdown and every entry. An amount you add waits in **By
category** with a red **Paid** button; the pen edits it there. Clicking Paid adds
it to the expenses, dated today, and the button turns green. Deleting that expense
turns it red again. The pen beside an expense's description edits it. The bin removes an unpaid row from that month, and a new
month starts with the previous month's amounts. They are kept per month in the git-ignored
`category_amounts.json`. Expenses are kept in the local, git-ignored
`expenses.json` file. The
`LAST_CATEGORIES` list in `expenses.py` sets which ones are always shown last.
**Manage categories**
adds, renames and deletes categories (kept in the git-ignored `categories.json`).

A readable month-by-month copy is written to `Expence.MD` (also git-ignored) at
startup and after every change. It is generated, so edit expenses in the tab.

## Privacy

Real exports are git-ignored (`*_holdings.csv`, `vested*.csv`), as are uploaded
statements and pre-import backups (`*.pdf`, `backups/`). Only
`sample_vested_holdings.csv` is tracked. Don't commit your actual portfolio.

## Files

- `portfolio.py` — CSV import, column detection, valuation model
- `pdf_import.py` — reads holdings out of a broker PDF statement
- `app.py` — Flask dashboard (tabs, combined views, PDF import routes)
- `expenses.py` — expense storage and monthly summaries
- `prices.py` — live Yahoo quotes with a short-lived cache
- `cli.py` — argparse CLI and table rendering
- `sample_vested_holdings.csv` — example export for a quick demo
