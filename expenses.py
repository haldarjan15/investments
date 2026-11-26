"""Household expense storage and monthly summaries.

Expenses live in a local, git-ignored JSON file (a list of records). Amounts are
in INR. Every write is atomic, and a file that can't be read is never overwritten.
"""

from __future__ import annotations

import copy
import json
import math
import os
import tempfile
import threading
import uuid
from datetime import date

# Used until the user first changes the list (then it lives in categories.json).
DEFAULT_CATEGORIES = [
    "Groceries", "Rent & Home", "Education",
    "Vehicle Cleaning", "Maid", "Cook", "Telegu Fees", "Maths Tuitions Fees",
    "Football Fees", "Gym Fees", "Noida Maintenance", "Electricity", "Internet",
    "School Fees Contribution", "Office Kiti", "Credit Card Bill", "Life Insurance",
    "Other",
]
# Always listed last, in this order, in By Category and in Expenses.
LAST_CATEGORIES = [
    "APEX for RD", "SBI for RD", "ICICI for RD", "Life Insurance",
    "Life Insurance Contribution", "Goat Farming Inv.", "School Fees Contribution",
    "Travel Inv.",
]
MAX_AMOUNT = 1e9
MAX_DESCRIPTION = 120
MAX_CATEGORY = 40
MIN_DATE = date(2000, 1, 1)  # rejects mistyped years such as 0026

# Flask serves requests on several threads; add/delete are read-modify-write.
_lock = threading.Lock()


class ExpenseError(ValueError):
    """Input the user can correct (message is shown on the form)."""


class DataFileError(ValueError):
    """A data file other than the expenses exists but can't be read."""

    def __init__(self, path: str, reason) -> None:
        super().__init__(str(reason))
        self.source = os.path.basename(path)


def load(path: str) -> list[dict]:
    """All expenses, newest first. A missing file means no expenses yet."""
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        rows = json.load(fh)
    if not isinstance(rows, list):
        raise ValueError("Expense data must be a JSON list.")
    try:
        # Same-day entries: most recently added first.
        return sorted(reversed(rows), key=lambda r: r["date"], reverse=True)
    except (KeyError, TypeError) as exc:
        raise ValueError("Expense data contains a malformed record.") from exc


def _write(path: str, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _json(data) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _save(path: str, rows: list[dict]) -> None:
    _write(path, _json(rows))


def _write_together(changes: list[tuple[str, str]]) -> None:
    """Write several files; if one fails, put the earlier ones back."""
    originals = []
    try:
        for path, text in changes:
            before = None
            if os.path.exists(path):
                with open(path, encoding="utf-8") as fh:
                    before = fh.read()
            _write(path, text)
            originals.append((path, before))
    except BaseException:
        for path, before in reversed(originals):
            if before is None:
                os.remove(path)
            else:
                _write(path, before)
        raise


def parse_amount(text: str | None) -> float:
    """A submitted amount as rupees to 2 decimals, or raise ExpenseError."""
    try:
        amount = float((text or "").replace(",", "").strip())
    except ValueError:
        amount = math.nan
    if not math.isfinite(amount) or round(amount, 2) <= 0 or amount > MAX_AMOUNT:
        raise ExpenseError("Enter an amount greater than zero.")
    return round(amount, 2)


def validate(form, names: list[str]) -> dict:
    """Turn submitted form fields into a checked record, or raise ExpenseError."""
    try:
        day = date.fromisoformat((form.get("date") or "").strip())
    except ValueError:
        raise ExpenseError("Enter a valid date.") from None

    if day < MIN_DATE:
        raise ExpenseError("Check the year on that date.")

    category = (form.get("category") or "").strip()
    if category not in names:
        raise ExpenseError("Pick a category from the list.")

    return {
        "date": day.isoformat(),
        "category": category,
        "description": clean_description(form.get("description")),
        "amount": parse_amount(form.get("amount")),
    }


def clean_description(text: str | None) -> str:
    return (text or "").strip()[:MAX_DESCRIPTION]


def set_description(path: str, expense_id: str, description: str) -> dict:
    """Change one expense's description (blank clears it) and return the expense."""
    with _lock:
        rows = load(path)
        found = next((r for r in rows if r["id"] == expense_id), None)
        if found is None:
            raise ExpenseError("That expense no longer exists. Refresh the page.")
        found["description"] = clean_description(description)
        _save(path, rows[::-1])
        return found


def delete(path: str, expense_id: str) -> dict | None:
    """Remove one expense and return it, or None if it was already gone."""
    with _lock:
        rows = load(path)
        found = next((r for r in rows if r["id"] == expense_id), None)
        if found:
            _save(path, [r for r in rows if r["id"] != expense_id][::-1])
        return found


def month_label(month: str) -> str:
    return date.fromisoformat(f"{month}-01").strftime("%B %Y")


def _previous_month(month: str) -> str:
    year, mon = int(month[:4]), int(month[5:])
    return f"{year - 1:04d}-12" if mon == 1 else f"{year:04d}-{mon - 1:02d}"


def summarize_month(rows: list[dict], month: str, today: date, extra_months=()) -> dict:
    """Totals, category breakdown and entries for one YYYY-MM month."""
    def total(prefix: str) -> float:
        return sum(r["amount"] for r in rows if r["date"].startswith(prefix))

    entries = [r for r in rows if r["date"].startswith(month)]
    spent = total(month)

    by_category: dict[str, dict] = {}
    for r in entries:
        c = by_category.setdefault(r["category"], {"name": r["category"], "amount": 0.0, "count": 0})
        c["amount"] += r["amount"]
        c["count"] += 1
    categories = sorted(by_category.values(), key=lambda c: c["amount"], reverse=True)
    for c in categories:
        c["pct"] = c["amount"] / spent * 100.0
        c["bar"] = c["amount"] / categories[0]["amount"] * 100.0  # relative to largest

    previous = _previous_month(month)
    months = {r["date"][:7] for r in rows} | {month, today.isoformat()[:7], *extra_months}
    return {
        "month": month,
        "month_label": month_label(month),
        "months": [{"value": m, "label": month_label(m)} for m in sorted(months, reverse=True)],
        "entries": entries,
        "spent": spent,
        "categories": categories,
        "previous_label": month_label(previous),
        "previous_spent": total(previous),
        "year": month[:4],
        "year_spent": total(f"{month[:4]}-"),
    }


# --------------------------------------------------------------------------- #
# By Category
#
# Amounts waiting to be paid are kept apart from the expenses, per month:
#   {"2026-11": {"Cook": {"amount": 6500.0, "description": ""}}}
# Paid adds an expense carrying the row's id as `sourceCategoryId`. Whether a row
# is paid is only ever read from the expenses, so removing that entry by any
# route makes the row unpaid again.
# --------------------------------------------------------------------------- #

def category_id(month: str, name: str) -> str:
    return f"{month}:{name}"


def load_category_amounts(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            saved = json.load(fh)
    except ValueError as exc:
        raise DataFileError(path, exc) from exc
    if not isinstance(saved, dict):
        raise DataFileError(path, "Category amounts must be a JSON object.")
    return saved


def carry_over(saved: dict, month: str, today: date, names: list[str] | None = None) -> dict:
    """Start a new month with the latest earlier month's amounts, unpaid.

    Applies to the current and future months until something in them changes;
    that first change saves the copy. A month that has been saved, even with
    every row removed, is left as it is, and so are past months. With `names`,
    categories that have since been deleted are not carried over.
    """
    try:
        date.fromisoformat(f"{month}-01")
    except ValueError:
        return saved
    if month in saved or month < today.isoformat()[:7]:
        return saved
    earlier = [m for m in saved if m < month]
    if not earlier:
        return saved
    rows = copy.deepcopy(saved[max(earlier)])
    if names is not None:
        rows = {name: state for name, state in rows.items() if name in names}
    return {**saved, month: rows}


def _load_for(amounts_path: str, names: list[str], month: str) -> dict:
    return carry_over(load_category_amounts(amounts_path), month, date.today(), names)


def last_position(name: str) -> int:
    """0 for an ordinary category, else its place among the ones listed last."""
    order = [n.casefold() for n in LAST_CATEGORIES]
    return order.index(name.casefold()) + 1 if name.casefold() in order else 0


def category_rows(rows: list[dict], saved: dict, month: str) -> list[dict]:
    """One month's By Category rows, with Paid derived from the expenses."""
    entries = {r["sourceCategoryId"]: r for r in rows if r.get("sourceCategoryId")}
    states = saved.get(month, {})
    prefix = category_id(month, "")
    names = list(states) + [
        key[len(prefix):] for key in entries
        if key.startswith(prefix) and key[len(prefix):] not in states
    ]

    out = []
    for name in names:
        state = states.get(name, {})
        entry = entries.get(category_id(month, name))
        amount = entry["amount"] if entry else state.get("amount")
        if amount is None:
            continue
        out.append({
            "id": category_id(month, name), "name": name, "amount": amount,
            "description": state.get("description", ""), "paid": entry is not None,
        })
    out.sort(key=lambda c: (last_position(c["name"]), -c["amount"]))
    largest = max((c["amount"] for c in out), default=0.0)
    total = sum(c["amount"] for c in out)
    for c in out:
        c["pct"] = c["amount"] / total * 100.0
        c["bar"] = c["amount"] / largest * 100.0
    return out


def _find_category(rows: list[dict], saved: dict, month: str, name: str) -> dict | None:
    return next((c for c in category_rows(rows, saved, month) if c["name"] == name), None)


def _category(rows: list[dict], saved: dict, month: str, name: str) -> dict:
    row = _find_category(rows, saved, month, name)
    if row is None:
        raise ExpenseError("That category is no longer listed. Refresh the page.")
    return row


def _save_amounts(path: str, saved: dict) -> None:
    _write(path, _json(saved))


def add_to_category(path: str, amounts_path: str, names: list[str], record: dict) -> None:
    """Add a validated amount to its category's row. Expenses are not touched."""
    month, name = record["date"][:7], record["category"]
    with _lock:
        saved = _load_for(amounts_path, names, month)
        row = _find_category(load(path), saved, month, name)
        if row and row["paid"]:
            raise ExpenseError(
                f"{name} is already paid for {month_label(month)}. Delete its expense entry to add more.")
        amount = round((row["amount"] if row else 0.0) + record["amount"], 2)
        if amount > MAX_AMOUNT:
            raise ExpenseError("That makes the category's amount too large.")
        notes = [n for n in (row["description"] if row else "", record["description"]) if n]
        saved.setdefault(month, {})[name] = {
            "amount": amount, "description": "; ".join(notes)[:MAX_DESCRIPTION],
        }
        _save_amounts(amounts_path, saved)


def set_category_amount(path: str, amounts_path: str, names: list[str], month: str, name: str, amount: float,
                        include_paid: bool = False) -> None:
    """Edit a By Category amount.

    A paid row is refused unless `include_paid` (Predicted Monthly Expenses);
    then the expense entry it created gets the new amount too, so the row,
    its expense and the month totals stay in step.
    """
    with _lock:
        rows = load(path)
        saved = _load_for(amounts_path, names, month)
        row = _category(rows, saved, month, name)
        if row["paid"] and not include_paid:
            raise ExpenseError("Delete the expense entry to edit this amount.")
        state = saved.setdefault(month, {}).setdefault(name, {"amount": amount, "description": row["description"]})
        state["amount"] = amount
        if not row["paid"]:
            _save_amounts(amounts_path, saved)
            return
        for r in rows:
            if r.get("sourceCategoryId") == row["id"]:
                r["amount"] = amount
        _write_together([(amounts_path, _json(saved)), (path, _json(rows[::-1]))])


def remove_category(path: str, amounts_path: str, names: list[str], month: str, name: str) -> None:
    """Take an unpaid row out of one month. Expenses are not touched."""
    with _lock:
        saved = _load_for(amounts_path, names, month)
        if _category(load(path), saved, month, name)["paid"]:
            raise ExpenseError("Delete the expense entry to remove this category.")
        del saved[month][name]
        _save_amounts(amounts_path, saved)


def mark_paid(path: str, amounts_path: str, names: list[str], month: str, name: str, today: date) -> None:
    """Add the category's current amount to the expenses, once."""
    with _lock:
        rows = load(path)
        saved = _load_for(amounts_path, names, month)
        row = _category(rows, saved, month, name)
        if row["paid"]:
            raise ExpenseError("That category is already paid.")
        _save_amounts(amounts_path, saved)  # keeps a carried-over month from shifting later
        _save(path, rows[::-1] + [{
            "id": uuid.uuid4().hex, "date": today.isoformat(), "category": name,
            "description": row["description"], "amount": row["amount"],
            "sourceCategoryId": row["id"],
        }])


# --------------------------------------------------------------------------- #
# The list of categories
# --------------------------------------------------------------------------- #

def load_categories(path: str) -> list[str]:
    if not os.path.exists(path):
        return list(DEFAULT_CATEGORIES)
    try:
        with open(path, encoding="utf-8") as fh:
            names = json.load(fh)
    except ValueError as exc:
        raise DataFileError(path, exc) from exc
    if not isinstance(names, list) or not names or not all(isinstance(n, str) and n for n in names):
        raise DataFileError(path, "Categories must be a JSON list of names.")
    return names


def _new_name(text: str | None, others: list[str]) -> str:
    name = " ".join((text or "").split())
    if not name:
        raise ExpenseError("Enter a category name.")
    if len(name) > MAX_CATEGORY:
        raise ExpenseError(f"Keep the category name to {MAX_CATEGORY} characters.")
    if name.casefold() in (n.casefold() for n in others):
        raise ExpenseError(f"There is already a category called {name}.")
    return name


def _require(names: list[str], name: str) -> None:
    if name not in names:
        raise ExpenseError("That category no longer exists. Refresh the page.")


def add_category(categories_path: str, text: str | None) -> None:
    with _lock:
        names = load_categories(categories_path)
        name = _new_name(text, names)
        # Keep a closing "Other" at the end.
        names.insert(len(names) - (names[-1] == "Other"), name)
        _write(categories_path, _json(names))


def rename_category(path: str, amounts_path: str, categories_path: str, old: str, text: str | None) -> None:
    """Rename everywhere: the list, every month's rows, and the expenses with their links."""
    with _lock:
        names = load_categories(categories_path)
        _require(names, old)
        new = _new_name(text, [n for n in names if n != old])
        if new == old:
            return
        rows, saved = load(path), load_category_amounts(amounts_path)
        if any(new in states for states in saved.values()) or any(r["category"] == new for r in rows):
            raise ExpenseError(f"Earlier entries already use the name {new}. Choose another name.")

        for r in rows:
            if r["category"] == old:
                r["category"] = new
            link = r.get("sourceCategoryId")
            if link and link[7:] == f":{old}":  # "YYYY-MM:name"
                r["sourceCategoryId"] = category_id(link[:7], new)
        saved = {
            month: {(new if name == old else name): state for name, state in states.items()}
            for month, states in saved.items()
        }
        _write_together([
            (path, _json(rows[::-1])),
            (amounts_path, _json(saved)),
            (categories_path, _json([new if n == old else n for n in names])),
        ])


def delete_category(path: str, amounts_path: str, categories_path: str, name: str) -> None:
    """Drop a category from the list and its unpaid rows from this month on.

    Expenses, paid rows and past months are kept.
    """
    with _lock:
        names = load_categories(categories_path)
        _require(names, name)
        if len(names) == 1:
            raise ExpenseError("Keep at least one category.")
        linked = {r.get("sourceCategoryId") for r in load(path)}
        saved = load_category_amounts(amounts_path)
        current = date.today().isoformat()[:7]
        for month, states in saved.items():
            if month >= current and category_id(month, name) not in linked:
                states.pop(name, None)
        _write_together([
            (amounts_path, _json(saved)),
            (categories_path, _json([n for n in names if n != name])),
        ])


# --------------------------------------------------------------------------- #
# Markdown report
# --------------------------------------------------------------------------- #

def _md(text: str) -> str:
    """Escape text so it can't break a Markdown table cell."""
    text = " ".join(text.split())
    for char in "\\|*_`[]":
        text = text.replace(char, "\\" + char)
    return text.replace("<", "&lt;").replace(">", "&gt;")


def report_text(rows: list[dict], money) -> str:
    """Every month, newest first. `money` formats an INR amount."""
    out = [
        "# Monthly Expenses", "",
        "Written automatically by the Expense Tracker tab. Changes made here are overwritten.", "",
    ]
    months = sorted({r["date"][:7] for r in rows}, reverse=True)
    if not months:
        return "\n".join(out + ["No expenses yet.", ""])

    data = [summarize_month(rows, m, date.today()) for m in months]
    out += ["| Month | Expenses | Total |", "|---|---:|---:|"]
    out += [f"| {d['month_label']} | {len(d['entries'])} | {money(d['spent'])} |" for d in data]
    out += [f"| **All months** | **{len(rows)}** | **{money(sum(r['amount'] for r in rows))}** |", ""]

    for d in data:
        out += [f"## {d['month_label']}", "", f"**Total: {money(d['spent'])}**", "", "### By category", ""]
        out += ["| Category | Amount | Share |", "|---|---:|---:|"]
        out += [f"| {_md(c['name'])} | {money(c['amount'])} | {c['pct']:.1f}% |" for c in d["categories"]]
        out += ["", "### Expenses", "", "| Date | Category | Description | Amount |", "|---|---|---|---:|"]
        out += [
            f"| {r['date']} | {_md(r['category'])} | {_md(r['description']) or '–'} | {money(r['amount'])} |"
            for r in d["entries"]
        ]
        out.append("")
    return "\n".join(out)


def write_report(path: str, report_path: str, money) -> None:
    """Rebuild the Markdown report from the saved expenses."""
    with _lock:
        _write(report_path, report_text(load(path), money))
