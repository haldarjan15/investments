"""Import holdings from a broker PDF statement.

Brokers hand out holdings / P&L statements as PDFs rather than CSVs, so this
module turns one into the same `Holding` objects the CSV importer produces. All
the column knowledge lives in portfolio.py — `detect_columns` matches header
wording, `parse_number` copes with ₹/$/commas, and `Holding.resolve` fills in
whichever of avg cost / invested / price / value the statement left out. A header
the CSV importer understands is therefore one this understands too.

Three strategies, tried in order:

  table  pdfplumber's table extraction, for statements drawn with ruling lines.
  words  column positions recovered from where words sit on the page. This is
         what handles a spreadsheet printed wider than the paper, where the
         columns continue on the next page and long values overflow into their
         neighbours (Zerodha's holdings statement does both).
  text   plain text lines, for statements that extract as flowing text with no
         reliable column geometry. The header line fixes the column order and
         each following line is read as "label, then N numbers".

Nothing here writes to disk; `to_csv_text` returns the CSV the caller can show
for review and then save.

    import pdf_import
    result = pdf_import.parse_pdf(open("statement.pdf", "rb").read())
    print(result.strategy, len(result.holdings), result.warnings)
    print(pdf_import.to_csv_text(result.holdings, "INR"))
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

import pdfplumber

from portfolio import COLUMN_ALIASES, Holding, _collapse, detect_columns, parse_number

# Fields worth pulling off a row once the header is mapped. Everything else in
# the statement (ISIN, sector, day's range…) is ignored.
_NUMERIC_FIELDS = (
    "quantity", "avg_cost", "current_price", "invested",
    "current_value", "price_change_pct", "prev_close",
)

# A row needs a way to name the holding and a quantity — the same minimum
# load_holdings() enforces on a CSV.
_REQUIRED = ("quantity",)
_IDENTIFIERS = ("symbol", "name")

# Header rows are near the top of a table but not always the first row (titles,
# "as on <date>" banners and blank spacer rows come first).
_MAX_HEADER_SCAN = 4

# Rows whose label is one of these are totals/section markers, not holdings.
_SKIP_LABELS = re.compile(
    r"^(total|grand total|sub ?total|subtotal|net|closing|opening|summary|"
    r"page \d+|continued|equity|mutual fund[s]?|stocks?)\b",
    re.IGNORECASE,
)

# A ticker: uppercase letters/digits with the punctuation Indian and US symbols
# use (BAJAJHCARE, BIRET-RR, BRK.B, M&M).
_TICKER = re.compile(r"^[A-Z][A-Z0-9&.\-]{0,19}$")

# A number as printed in a statement: 1,234.56 / (1,234.56) / -1234.56 / 12.5%
_NUMBER = re.compile(r"^\(?[-+]?[\d,]+(?:\.\d+)?\)?%?$")

# Stated-vs-computed P&L is flagged past this relative gap; a looser tolerance
# than you'd want for accounting, because brokers round prices in the display.
_PNL_TOLERANCE = 0.01

# --- word-geometry tuning ---
_LINE_TOL = 3.0      # points: words this close vertically are on the same row
_X_TOL = 3.0         # points: a word starting this close to an anchor is in it
# Real columns sit further apart than this. Long text wrapping inside one cell
# puts words at near-identical positions row after row ("Equity - Mid Cap"),
# which would otherwise look like three narrow columns.
_MIN_COL_GAP = 14.0
# How far a heading may sit from its column's left edge and still be its title.
_HEADER_TOL = 6.0
# Bigger than the space between words of one heading, smaller than the gap
# between two headings. Separates "Instrument Type" (one title) from
# "Type" / "Quantity" (two).
_HEADING_GAP = 6.0
# A column anchor has to recur down the page. Long text (a fund's full name)
# wraps its own words at arbitrary x, and those one-off positions must not be
# mistaken for columns.
_ANCHOR_SHARE = 0.6
# A value glued onto the text of the cell before it ("Cap3703.821"): the
# statement's own column was too narrow, so the number ran on.
_GLUED_NUMBER = re.compile(r"^(.*[^\d\s.,])([\d,]+(?:\.\d+)?)$")
# Placeholders brokers print for "not applicable" in a column.
_PLACEHOLDERS = {"-", "--", "–", "n/a", "na", "nil"}
# "ETF" as a word, not the letters buried inside NETFlix.
_ETF = re.compile(r"\betfs?\b", re.I)
# A mutual fund's mandate as brokers print it in a type column.
_FUND_MANDATE = re.compile(r"\b(equity|debt|hybrid|solution|commodit\w+)\s*[-–]\s*\w", re.I)
# Shortest alias allowed to match a heading by containment rather than exactly;
# below this, short words like "type" match far too much.
_MIN_CONTAINED_ALIAS = 5


class PdfImportError(Exception):
    """Raised when the PDF can't be opened or holds nothing recognisable."""


@dataclass
class ParseResult:
    """Everything the preview page needs to describe what was parsed."""

    holdings: list[Holding]
    columns: dict[str, str] = field(default_factory=dict)
    strategy: str = ""
    pages: int = 0
    skipped: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def has_price_change(self) -> bool:
        return any(h.price_change_pct is not None for h in self.holdings)


# --------------------------------------------------------------------------- #
# Row -> Holding
# --------------------------------------------------------------------------- #

def _clean(cell: object) -> str:
    """Flatten a table cell to a single-line string (pdfplumber embeds \\n)."""
    text = re.sub(r"\s+", " ", str(cell or "")).strip()
    return "" if text.lower() in _PLACEHOLDERS else text


def _is_number(token: str) -> bool:
    return bool(_NUMBER.match(token)) and any(c.isdigit() for c in token)


def _signed(raw: str | None) -> float | None:
    """parse_number, but reading accountant's parentheses as negative."""
    if raw is None:
        return None
    text = str(raw).strip()
    value = parse_number(text)
    if value is not None and value > 0 and text.startswith("(") and text.endswith(")"):
        return -value
    return value


def _asset_class(name: str | None, symbol: str | None, stated: str) -> str:
    """Settle on Stock / ETF / Mutual Fund for a holding.

    Feeds the Stocks / Mutual Funds sections the dashboard already renders. The
    statement's own type column is used, but only after the name has had its
    say: Zerodha labels a mutual fund by its mandate ("Equity - Mid Cap"), which
    taken literally would file every fund under equities.
    """
    label = f"{name or ''} {symbol or ''}".lower()
    text = f"{label} {stated}".lower()
    # The holding's own name decides ETF, not the type column: Zerodha files an
    # index fund under "Others - Index Funds/ETFs", which would otherwise make
    # every index fund an ETF. ETF has to be a word of its own — "Netflix"
    # contains the letters.
    if _ETF.search(label):
        return "ETF"
    if re.search(r"\b(direct|regular)\s+plan\b|\belss\b|\bfund\b|\bnav\b|\bmf\b", text):
        return "Mutual Fund"
    if _ETF.search(stated):
        return "ETF"
    # A fund's mandate ("Equity - Large Cap", "Debt - Liquid") in the type
    # column. A share is just "Equity" or "Stock" — the sub-category after the
    # dash is what marks it as a fund.
    if _FUND_MANDATE.search(stated):
        return "Mutual Fund"
    return stated or "Stock"


def _build_holding(values: dict[str, str], warnings: list[str]) -> Holding | None:
    """Turn one mapped row into a resolved Holding, or None if it isn't one."""
    symbol = _clean(values.get("symbol"))
    name = _clean(values.get("name"))
    if not symbol:
        symbol, name = name, ""
    if not symbol or _SKIP_LABELS.match(symbol):
        return None

    numbers = {f: _signed(values.get(f)) for f in _NUMERIC_FIELDS}
    if numbers["quantity"] is None:
        return None

    asset_class = _asset_class(name, symbol, _clean(values.get("asset_class")))

    holding = Holding(
        symbol=symbol,
        quantity=numbers["quantity"],
        avg_cost=numbers["avg_cost"],
        current_price=numbers["current_price"],
        invested=numbers["invested"],
        current_value=numbers["current_value"],
        name=name or None,
        price_change_pct=numbers["price_change_pct"],
        prev_close=numbers["prev_close"],
        asset_class=asset_class,
    )
    holding.resolve()
    if holding.invested is None and holding.current_value is None:
        return None

    _check_stated_pnl(holding, values, warnings)
    return holding


def _check_stated_pnl(holding: Holding, values: dict[str, str], warnings: list[str]) -> None:
    """Compare the statement's own P&L against qty x prices.

    A mis-mapped column is the likeliest way this importer goes wrong, and a
    statement that prints its own profit/loss gives us a free check on it.
    """
    stated = _signed(values.get("pnl"))
    if stated is None or holding.pnl is None:
        return
    scale = max(abs(stated), abs(holding.pnl), 1.0)
    if abs(stated - holding.pnl) / scale > _PNL_TOLERANCE:
        warnings.append(
            f"{holding.symbol}: statement shows P&L {stated:,.2f} but "
            f"quantity x prices gives {holding.pnl:,.2f} — check the columns."
        )


# --------------------------------------------------------------------------- #
# Header handling
# --------------------------------------------------------------------------- #

# P&L columns aren't part of the Holding model (it derives P&L), but finding one
# lets us cross-check. Kept here rather than in portfolio.py's COLUMN_ALIASES so
# the CSV importer's behaviour is untouched.
_PNL_ALIASES = [
    "p l", "pnl", "profit loss", "profit and loss", "unrealised p l",
    "unrealized p l", "net pnl", "net p l", "gain loss", "returns",
    "investment returns", "total pnl", "unrealised pnl", "unrealized pnl",
]


def _map_header(cells: list[str]) -> dict[str, int] | None:
    """Map logical field -> column index, or None if this isn't a header row.

    Delegates the wording match to detect_columns() so PDF and CSV headers are
    recognised by exactly the same rules.
    """
    headers = [_clean(c) for c in cells]
    if not any(headers):
        return None

    # detect_columns works on header text; recover the index by position.
    mapping = detect_columns(headers)
    index = {field: headers.index(header) for field, header in mapping.items()}

    taken = set(index.values())
    for i, header in enumerate(headers):
        if i in taken or not header:
            continue
        if _collapse(header) in {_collapse(a) for a in _PNL_ALIASES}:
            index["pnl"] = i
            break

    if not any(f in index for f in _IDENTIFIERS):
        return None
    if not all(f in index for f in _REQUIRED):
        return None
    return index


def _row_values(cells: list[str], index: dict[str, int]) -> dict[str, str]:
    return {
        field: _clean(cells[i])
        for field, i in index.items()
        if i < len(cells)
    }


def _describe(index: dict[str, int], headers: list[str]) -> dict[str, str]:
    """Field -> the header text it was matched to, for the preview footer."""
    return {
        field: _clean(headers[i])
        for field, i in sorted(index.items(), key=lambda kv: kv[1])
        if i < len(headers)
    }


# --------------------------------------------------------------------------- #
# Strategy 1: tables
# --------------------------------------------------------------------------- #

def _parse_tables(pdf: pdfplumber.PDF, warnings: list[str]) -> tuple[list[Holding], dict[str, str], int]:
    """Read holdings from ruled/aligned tables.

    A table that runs onto the next page often drops its header; when the column
    count still matches, the previous page's mapping is reused.
    """
    holdings: list[Holding] = []
    columns: dict[str, str] = {}
    skipped = 0
    carried: tuple[dict[str, int], int, list[str]] | None = None  # mapping, width, headers

    for page in pdf.pages:
        for table in page.extract_tables():
            rows = [[_clean(c) for c in row] for row in table if any(_clean(c) for c in row)]
            if not rows:
                continue

            index: dict[str, int] | None = None
            start = 0
            for i, row in enumerate(rows[:_MAX_HEADER_SCAN]):
                found = _map_header(row)
                if found:
                    index, start = found, i + 1
                    carried = (found, len(row), row)
                    columns = columns or _describe(found, row)
                    break

            if index is None:
                # Headerless continuation of the last table we understood.
                if carried and len(rows[0]) == carried[1]:
                    index, start = carried[0], 0
                else:
                    continue

            for row in rows[start:]:
                holding = _build_holding(_row_values(row, index), warnings)
                if holding:
                    holdings.append(holding)
                elif any(row):
                    skipped += 1

    return holdings, columns, skipped


# --------------------------------------------------------------------------- #
# Strategy 2: word geometry
#
# Some statements are a spreadsheet printed wider than the page: page 1 holds
# the first few columns, page 2 the next few for the *same* rows, and any value
# too long for its column is painted over the neighbouring one. Reading such a
# page as text gives interleaved nonsense ("FINANCIAL SERVICE1S0" is a sector
# and a quantity on top of each other), so columns are recovered from where the
# words actually sit instead.
# --------------------------------------------------------------------------- #

def _page_lines(page) -> list[list[dict]]:
    """Words grouped into visual rows, each sorted left to right.

    `use_text_flow` keeps words in the order the PDF draws them, which matters
    here: sorting by x would interleave two overlapping cells into one unusable
    word ("(Loan)" over "Average" becoming "(ALvoearna)ge").
    """
    words = sorted(page.extract_words(use_text_flow=True), key=lambda w: w["top"])
    lines: list[list[dict]] = []
    for w in words:
        if lines and abs(w["top"] - lines[-1][0]["top"]) <= _LINE_TOL:
            lines[-1].append(w)
        else:
            lines.append([w])
    return [sorted(line, key=lambda w: w["x0"]) for line in lines]


def _has_number(line: list[dict]) -> bool:
    """Does this row print a figure — even one that ran on from the cell before?

    "Cap3703.821" is a quantity whose column was too narrow. Counting it keeps
    that row inside the block instead of cutting the table in half at it.
    """
    return any(_is_number(w["text"]) or _GLUED_NUMBER.match(w["text"]) for w in line)


def _data_block(lines: list[list[dict]]) -> tuple[list[list[dict]], list[dict]] | None:
    """The holdings rows and the header line above them.

    Every holding prints at least one figure, so the rows are the longest run of
    consecutive lines that all do. Taking the longest run is what separates them
    from the four-line summary block ("Invested Value 549883.1", …) higher up
    the page, which looks identical line by line.
    """
    best: tuple[int, int] = (0, 0)   # start, length
    start = None
    for i, line in enumerate(lines + [[]]):
        if line and _has_number(line):
            start = i if start is None else start
            continue
        if start is not None:
            if i - start > best[1]:
                best = (start, i - start)
            start = None

    first, length = best
    if length < 2 or first == 0:
        return None
    return lines[first:first + length], lines[first - 1]


def _column_anchors(rows: list[list[dict]], header: list[dict]) -> list[float]:
    """Left edges shared by most data rows — one per column.

    Cells are left-aligned to their column, so a word starting at the same x on
    row after row marks a column. Positions that show up only occasionally are
    wrapped text, not structure.
    """
    counts: dict[float, int] = {}
    for row in rows:
        seen: list[float] = []
        for w in row:
            x = w["x0"]
            match = next((a for a in counts if abs(a - x) <= _X_TOL), None)
            anchor = match if match is not None else x
            if anchor not in seen:
                seen.append(anchor)
                counts[anchor] = counts.get(anchor, 0) + 1

    threshold = max(2, int(len(rows) * _ANCHOR_SHARE))
    found = sorted((a for a, n in counts.items() if n >= threshold))

    # A long value wrapping inside its cell puts words at the same place on
    # several rows, which looks exactly like a column. What tells them apart is
    # the header: a real column is announced up there, or — for a column whose
    # heading overflowed past it — it holds figures rather than prose.
    titles = _heading_starts(header)
    kept = [
        a for a in found
        if any(abs(a - t) <= _HEADER_TOL for t in titles) or _mostly_numeric(rows, a)
    ]

    # Collapse near-neighbours to the one seen on more rows.
    anchors: list[float] = []
    for a in kept:
        if anchors and a - anchors[-1] < _MIN_COL_GAP:
            if counts[a] > counts[anchors[-1]]:
                anchors[-1] = a
            continue
        anchors.append(a)
    return anchors


def _heading_starts(header: list[dict]) -> list[float]:
    """Where each heading begins, joining the words that make up one title.

    "Instrument Type" is one heading printed as two words a space apart, so only
    "Instrument" marks a column. Without this, the second word of every
    multi-word heading would vouch for a column that isn't there.
    """
    starts: list[float] = []
    end = None
    for w in sorted(header, key=lambda w: w["x0"]):
        if end is None or w["x0"] - end > _HEADING_GAP:
            starts.append(w["x0"])
        end = max(end or 0.0, w["x1"])
    return starts


def _mostly_numeric(rows: list[list[dict]], anchor: float) -> bool:
    """Is the word starting at this position a figure on most rows?"""
    at = [w for row in rows for w in row if abs(w["x0"] - anchor) <= _X_TOL]
    return bool(at) and sum(1 for w in at if _is_number(w["text"])) >= len(at) * 0.6


def _bucket(line: list[dict], anchors: list[float]) -> list[str]:
    """Join each row's words into the column they start in.

    A value wider than its column spills right, so words are placed by where
    they *start*, not where they end.
    """
    cells = [""] * len(anchors)
    for w in line:
        col = 0
        for i, a in enumerate(anchors):
            if w["x0"] + _X_TOL >= a:
                col = i
        cells[col] = f"{cells[col]} {w['text']}".strip()
    return cells


def _contained_field(heading: str) -> str | None:
    """Best field for a heading polluted by a neighbouring cell's text.

    "(Loan) Average Price" is the Average Price column with the tail of
    "Quantity Pledged (Loan)" printed over it. The longest alias inside the
    heading wins, so "average price" beats the bare "price" it also contains.
    """
    text = _collapse(heading)
    best: tuple[int, str] | None = None
    candidates = [(f, a) for f, aliases in COLUMN_ALIASES.items() for a in aliases]
    candidates += [("pnl", a) for a in _PNL_ALIASES]
    for field_name, alias in candidates:
        key = _collapse(alias)
        if len(key) >= _MIN_CONTAINED_ALIAS and key in text:
            if best is None or len(key) > best[0]:
                best = (len(key), field_name)
    return best[1] if best else None


def _map_columns(headings: list[str]) -> dict[str, int]:
    """Field -> column index, matching headings exactly before falling back.

    Unlike `_map_header` this keeps whatever it finds rather than insisting on a
    full set: a page holding only part of a wide table legitimately has no
    symbol or quantity of its own, and the exact matches it does have still
    count once the page is stitched onto its neighbour.
    """
    index = {f: headings.index(h) for f, h in detect_columns(headings).items()}
    taken = set(index.values())
    for i, heading in enumerate(headings):
        if i in taken or not heading:
            continue
        found = _contained_field(heading)
        if found and found not in index:
            index[found] = i
            taken.add(i)
    return index


def _repair_glued(cells: list[str], index: dict[str, int]) -> None:
    """Recover a figure that ran on from the cell before it.

    When a column the header says is numeric came out empty and its left
    neighbour ends in digits, the value overflowed rather than went missing.
    """
    for field_name, i in index.items():
        if field_name not in _NUMERIC_FIELDS or i == 0 or cells[i]:
            continue
        match = _GLUED_NUMBER.match(cells[i - 1])
        if match:
            cells[i - 1], cells[i] = match.group(1).strip(), match.group(2)


def _parse_page_columns(page) -> tuple[dict[str, int], list[list[str]], list[str]] | None:
    """One page as (field -> column, data rows, heading per column)."""
    block = _data_block(_page_lines(page))
    if block is None:
        return None
    data, header = block

    anchors = _column_anchors(data, header)
    if len(anchors) < 2:
        return None

    headings = _bucket(header, anchors)
    index = _map_columns(headings)
    if not index:
        return None

    rows = []
    for line in data:
        cells = _bucket(line, anchors)
        _repair_glued(cells, index)
        rows.append(cells)
    return index, rows, headings


def _parse_words(pdf: pdfplumber.PDF, warnings: list[str]) -> tuple[list[Holding], dict[str, str], int]:
    """Read holdings from word positions, stitching column slices back together.

    A page whose header names no symbol or name is not a new table — it is the
    rest of the columns for the rows already read, so its cells are merged into
    them side by side. The first slice wins any field both claim, which keeps
    the real "Quantity" from page one ahead of the "Quantity Long Term" that
    happens to sit in the same place on page two.
    """
    sections: list[dict] = []
    for page in pdf.pages:
        parsed = _parse_page_columns(page)
        if not parsed:
            continue
        index, rows, headings = parsed
        described = _describe(index, headings)
        values = [{f: cells[i] for f, i in index.items() if i < len(cells)} for cells in rows]

        if any(f in index for f in _IDENTIFIERS):
            sections.append({"values": values, "columns": described})
        elif sections and len(values) == len(sections[-1]["values"]):
            for base, extra in zip(sections[-1]["values"], values):
                for f, v in extra.items():
                    if not base.get(f):
                        base[f] = v
            for f, h in described.items():
                sections[-1]["columns"].setdefault(f, h)
        else:
            warnings.append(
                f"Skipped a block of {len(values)} rows that didn't line up with the "
                "holdings above it."
            )

    holdings: list[Holding] = []
    columns: dict[str, str] = {}
    skipped = 0
    seen: set[str] = set()
    for section in sections:
        columns.update({f: h for f, h in section["columns"].items() if f not in columns})
        for values in section["values"]:
            holding = _build_holding(values, warnings)
            if not holding:
                skipped += 1
                continue
            # A statement that prints equity, funds, then a combined section
            # lists every holding twice; keep the first of each.
            key = holding.symbol.strip().upper()
            if key in seen:
                continue
            seen.add(key)
            holdings.append(holding)

    return holdings, columns, skipped


# --------------------------------------------------------------------------- #
# Strategy 3: text lines
# --------------------------------------------------------------------------- #

def _split_line(line: str) -> tuple[str, list[str]]:
    """Split "Reliance Industries RELIANCE 10 1,200.50 1,310.00" into
    ("Reliance Industries RELIANCE", ["10", "1,200.50", "1,310.00"]).

    Statements print the label first and every figure after it, so the trailing
    run of numeric tokens is the data and whatever precedes it is the label.
    """
    tokens = line.split()
    cut = len(tokens)
    while cut > 0 and _is_number(tokens[cut - 1]):
        cut -= 1
    return " ".join(tokens[:cut]), tokens[cut:]


# Longest heading worth trying to match, in tokens ("Total Shares Held (USD)").
_MAX_HEADING_TOKENS = 4


def _segment_header(tokens: list[str]) -> list[str]:
    """Group a run-together header line back into individual headings.

    Extracted text gives no column boundaries — "Name Ticker Total Shares Held
    Average Cost (USD)" arrives as one line — so headings are recovered by
    greedily matching the longest run of tokens that is a known column name.
    Unmatched tokens stand alone and simply won't map to a field.
    """
    known = {
        _collapse(alias)
        for aliases in COLUMN_ALIASES.values() for alias in aliases
    } | {_collapse(a) for a in _PNL_ALIASES}

    headings: list[str] = []
    i = 0
    while i < len(tokens):
        for width in range(min(_MAX_HEADING_TOKENS, len(tokens) - i), 0, -1):
            candidate = " ".join(tokens[i:i + width])
            if width == 1 or _collapse(candidate) in known:
                headings.append(candidate)
                i += width
                break
    return headings


def _text_header(line: str) -> tuple[dict[str, int], list[str]] | None:
    """Map a text header line to (field -> column position, heading texts)."""
    tokens = line.split()
    if len(tokens) < 3:
        return None
    headings = _segment_header(tokens)
    index = _map_header(headings)
    if not index or sum(1 for f in index if f in _NUMERIC_FIELDS) < 2:
        return None
    return index, headings


def _parse_text(pdf: pdfplumber.PDF, warnings: list[str]) -> tuple[list[Holding], dict[str, str], int]:
    """Read holdings from flowing text, using the header line for column order.

    Each row is read as "label, then every figure after it": the trailing run of
    numbers is matched against the header's numeric columns in order, and the
    leading label supplies the symbol and name.
    """
    holdings: list[Holding] = []
    columns: dict[str, str] = {}
    skipped = 0
    order: list[str] = []       # numeric fields, in the order the header prints them
    labels: list[str] = []      # symbol/name, whichever the header has
    ragged = False

    for page in pdf.pages:
        for raw in (page.extract_text() or "").splitlines():
            line = raw.strip()
            if not line:
                continue

            header = _text_header(line)
            if header:
                index, headings = header
                order = [f for f, _ in sorted(
                    ((f, i) for f, i in index.items() if f in _NUMERIC_FIELDS or f == "pnl"),
                    key=lambda kv: kv[1],
                )]
                labels = [f for f in ("symbol", "name") if f in index]
                columns = columns or _describe(index, headings)
                continue

            if not order:
                continue

            label, numbers = _split_line(line)
            if not label or len(numbers) < 2 or _SKIP_LABELS.match(label):
                continue

            # Columns the header didn't name still print figures; the leading ones
            # line up, so zip from the left and let resolve() derive the rest.
            if len(numbers) != len(order):
                ragged = True
            values = dict(zip(order, numbers))
            values.update(_split_label(label, labels))

            holding = _build_holding(values, warnings)
            if holding:
                holdings.append(holding)
            else:
                skipped += 1

    if ragged:
        warnings.append(
            "Some rows printed a different number of figures than the header lists — "
            "check the quantities and prices below line up with the statement."
        )
    return holdings, columns, skipped


def _split_label(label: str, fields: list[str]) -> dict[str, str]:
    """Split a row's leading text into symbol and/or name.

    Which of the two to fill comes from the header: a statement with both
    columns has the ticker as its own word (usually last), one with only a name
    column keeps the label whole.
    """
    words = label.split()
    if "symbol" in fields and "name" in fields and len(words) > 1:
        if _TICKER.match(words[-1]):
            return {"symbol": words[-1], "name": " ".join(words[:-1])}
        if _TICKER.match(words[0]):
            return {"symbol": words[0], "name": " ".join(words[1:])}
    if fields == ["name"]:
        return {"name": label}
    return {"symbol": label}


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #

def parse_pdf(data: bytes, password: str | None = None) -> ParseResult:
    """Parse a broker PDF into holdings.

    Raises PdfImportError for an unreadable/locked PDF or one with no holdings
    in it; parsing quirks short of that come back as `warnings` so the preview
    can show them and let you decide.
    """
    if not data:
        raise PdfImportError("The uploaded file is empty.")

    warnings: list[str] = []
    try:
        pdf = pdfplumber.open(io.BytesIO(data), password=password or "")
    except Exception as exc:
        # pdfplumber wraps pdfminer's PDFPasswordIncorrect in a PdfminerException
        # carrying no message, so the encryption marker in the file is what tells
        # a locked PDF apart from a corrupt one.
        if b"/Encrypt" in data:
            raise PdfImportError(
                "Couldn't open this PDF with that password. Broker statements are "
                "usually locked with your PAN or date of birth."
                if password else
                "This PDF is password protected — enter its password and try again."
            ) from exc
        raise PdfImportError(f"Could not read this PDF: {exc or type(exc).__name__}") from exc

    with pdf:
        pages = len(pdf.pages)
        holdings, columns, skipped = _parse_tables(pdf, warnings)
        strategy = "table"
        if not holdings:
            attempt: list[str] = []
            holdings, columns, skipped = _parse_words(pdf, attempt)
            strategy = "column positions"
            if not holdings:
                attempt = []
                holdings, columns, skipped = _parse_text(pdf, attempt)
                strategy = "text"
            warnings.append(f"No ruled table found — read the statement by {strategy}.")
            warnings.extend(attempt)

    if not holdings:
        raise PdfImportError(
            f"No holdings found in this PDF ({pages} page{'s' if pages != 1 else ''}). "
            "It may be a scanned image rather than a text PDF, or a statement type "
            "this importer doesn't recognise."
        )

    if skipped:
        warnings.append(f"{skipped} row{'s' if skipped != 1 else ''} skipped (totals, headers or unreadable).")

    missing = [f for f in ("avg_cost", "invested") if all(getattr(h, f) is None for h in holdings)]
    if missing:
        warnings.append(
            "No cost basis column found — invested amount and P&L will be blank."
        )

    return ParseResult(
        holdings=holdings,
        columns=columns,
        strategy=strategy,
        pages=pages,
        skipped=skipped,
        warnings=warnings,
    )


def to_csv_text(holdings: list[Holding], currency: str = "USD") -> str:
    """Render holdings as the CSV shape load_holdings() reads back.

    Prices are written rather than totals so `Holding.resolve` recomputes the
    values, and the daily-change column only appears when the statement had one.
    """
    unit = "INR" if currency == "INR" else "USD"
    has_change = any(h.price_change_pct is not None for h in holdings)

    headers = ["Name", "Ticker", "Quantity", f"Average Cost ({unit})", f"Current Price ({unit})", "Type"]
    if has_change:
        headers.append("Daily Change (%)")

    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(headers)
    for h in holdings:
        row = [
            h.name or "",
            h.symbol,
            # .12g, not :g — the default 6 significant digits would round a
            # mutual fund's 3703.821 units down to 3703.82.
            f"{h.quantity:.12g}",
            "" if h.avg_cost is None else f"{h.avg_cost:.4f}".rstrip("0").rstrip("."),
            "" if h.current_price is None else f"{h.current_price:.4f}".rstrip("0").rstrip("."),
            h.asset_class or "",
        ]
        if has_change:
            row.append("" if h.price_change_pct is None else f"{h.price_change_pct:.2f}")
        writer.writerow(row)
    return buf.getvalue()
