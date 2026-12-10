"""
reconcile.py — compare a bank statement export (CSV) with the expenses you've
logged, to find money that left your account without ever being logged.

Stateless on purpose: the CSV is parsed and compared in memory and nothing
from it is stored unless you choose to add a row. No AI is involved.

Reads Chase statement PDFs too (see parse_statement_pdf).

Understands Chase's two CSV layouts:
  checking/savings: Details, Posting Date, Description, Amount, Type, Balance, ...
  credit card:      Transaction Date, Post Date, Description, Category, Type, Amount, Memo
In both, a negative Amount is money out and a positive one is money in.
"""

import csv
import io
import itertools
import logging
import re
from datetime import date, datetime, timedelta

import database

# A purchase is usually logged the day it happens but posts a few days later.
MATCH_WINDOW_DAYS = 5


class CsvError(ValueError):
    """The file isn't a bank export we can read; the message is shown to the user."""


def _parse_date(text):
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    raise CsvError(f'Couldn\'t read the date "{text}"')


def _parse_amount(text):
    cleaned = text.strip().replace("$", "").replace(",", "")
    if cleaned.startswith("(") and cleaned.endswith(")"):  # accounting style: (12.34)
        cleaned = "-" + cleaned[1:-1]
    try:
        return float(cleaned)
    except ValueError:
        raise CsvError(f'Couldn\'t read the amount "{text}"')


def parse_bank_csv(text):
    """CSV text -> [{"date": date, "description": str, "amount": float}], where
    amount is signed (negative = money out). Rows with a blank amount are skipped."""
    reader = csv.reader(io.StringIO(text.lstrip("﻿")))
    header = next(reader, None)
    if not header:
        raise CsvError("That file is empty.")

    columns = {name.strip().lower(): i for i, name in enumerate(header)}
    date_col = columns.get("transaction date", columns.get("posting date", columns.get("date")))
    desc_col = columns.get("description")
    amount_col = columns.get("amount")
    if date_col is None or desc_col is None or amount_col is None:
        raise CsvError(
            "This doesn't look like a Chase export — I need Date, Description and Amount columns. "
            "Download it from Chase as CSV."
        )

    rows = []
    for line in reader:
        if len(line) <= max(date_col, desc_col, amount_col) or not line[amount_col].strip():
            continue
        rows.append({
            "date": _parse_date(line[date_col]),
            "description": " ".join(line[desc_col].split()),
            "amount": _parse_amount(line[amount_col]),
        })
    if not rows:
        raise CsvError("I couldn't find any transactions in that file.")
    return rows


_MONEY_END = re.compile(r"(?<![\w$])\d[\d,]*\.\d{2}$")
_PERIOD = re.compile(r"(\w+ \d{1,2}, \d{4}) through (\w+ \d{1,2}, \d{4})")
_BALANCE = re.compile(r"(Beginning|Ending) Balance \$([\d,]+\.\d{2})")
_ROW_START = re.compile(r"^(\d{2})/(\d{2})\s")
_EXPLICIT_DEBIT = re.compile(r"- ?([\d,]+\.\d{2}) [\d,]+\.\d{2}$")


def _money(text):
    return float(text.replace(",", ""))


def _year_for(month, day, anchor):
    """The year that puts MM/DD on or just before `anchor` (a date): a 12/30
    purchase on a statement ending in January belongs to the previous year."""
    year = anchor.year
    if date(year, month, day) > anchor + timedelta(days=7):
        year -= 1
    return date(year, month, day)


def parse_statement_pdf(data):
    """A Chase checking statement PDF -> the same [{"date", "description",
    "amount"}] rows parse_bank_csv gives (negative = money out).

    The PDF prints a running balance on every row but not always the amount
    (deposit amounts land elsewhere on the page), so each amount is the change
    in balance from the row before. That also gives a built-in check: the rows
    must walk from the Beginning Balance to the Ending Balance exactly, or we
    stop rather than hand back numbers we can't vouch for."""
    try:
        from pypdf import PdfReader
        logging.getLogger("pypdf").setLevel(logging.ERROR)
        text = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)
    except Exception:
        raise CsvError("I couldn't open that PDF.")

    period, balances = _PERIOD.search(text), dict(_BALANCE.findall(text))
    if not period or "Beginning" not in balances or "Ending" not in balances:
        raise CsvError("That doesn't look like a Chase checking statement. Try the CSV download instead.")
    end = datetime.strptime(period.group(2), "%B %d, %Y").date()

    # Rows start with MM/DD; a long description wraps onto following lines until
    # one ends with the money columns.
    raw_rows, current = [], None
    for line in (l.strip() for l in text.split("\n")):
        if _ROW_START.match(line):
            current = [line]
        elif current is not None and len(current) < 4:
            current.append(line)
        else:
            continue
        joined = " ".join(current)
        if _MONEY_END.search(joined):
            raw_rows.append(joined)
            current = None

    balance = _money(balances["Beginning"])
    rows = []
    for joined in raw_rows:
        new_balance = _money(_MONEY_END.search(joined).group())
        amount = round(new_balance - balance, 2)
        balance = new_balance

        explicit = _EXPLICIT_DEBIT.search(joined)
        if explicit and abs(_money(explicit.group(1)) + amount) > 0.005:
            raise CsvError("I couldn't read all of this statement reliably. Try the CSV download instead.")

        month, day = (int(x) for x in _ROW_START.match(joined).groups())
        posted = _year_for(month, day, end)
        description = joined[5:].strip()
        description = re.sub(r"^\d{2}/\d{2}\s+", "", description)            # a second leading date
        purchase = re.match(r"^(?:Recurring )?Card Purchase(?: With Pin)?\s+(\d{2})/(\d{2})\s+(.*)$", description)
        if purchase:                                                         # the day you actually paid
            posted = _year_for(int(purchase.group(1)), int(purchase.group(2)), posted)
            description = purchase.group(3)
        description = re.sub(r"\s+Card \d{4}\s+-?\s*[\d,]+\.\d{2}\s+[\d,]+\.\d{2}$", "", description)
        description = re.sub(r"\s+-?\s*[\d,]+\.\d{2}(\s+[\d,]+\.\d{2})?$", "", description)
        rows.append({"date": posted, "description": " ".join(description.split()), "amount": amount})

    if abs(balance - _money(balances["Ending"])) > 0.005:
        raise CsvError("I couldn't read all of this statement reliably. Try the CSV download instead.")
    if not rows:
        raise CsvError("I couldn't find any transactions in that statement.")
    return rows


def merchant_key(description):
    """A rough merchant identity for grouping bank rows: the description minus
    the card-purchase boilerplate, first two words. "POS DEBIT  MTA*NYCT PAYGO
    NEW YORK NY" and "MTA*NYCT PAYGO" both become "MTA*NYCT PAYGO"."""
    text = re.sub(r"^(POS DEBIT|CARD PURCHASE( WITH PIN)?|RECURRING CARD PURCHASE)\s+", "", description.upper())
    return " ".join(text.split()[:2])


def _days_apart(logged_date, bank_date):
    return abs((datetime.strptime(logged_date, "%Y-%m-%d").date() - bank_date).days)


def pair_up(bank_rows, logged):
    """Pair bank rows with logged expenses, each used once. Returns
    (pairs, unmatched_bank_rows, unmatched_logged_rows), where each pair is
    (the logged expense, [the bank rows it covers]).

    Pass 1 is one-to-one: same amount, within MATCH_WINDOW_DAYS, closest date
    first. Pass 2 handles one logged entry covering several bank charges —
    a subway round trip logged as $6 is two $3 swipes on the statement — by
    finding 2 or 3 leftover rows from the same merchant that add up to it."""
    free = list(logged)
    unmatched_bank, pairs = [], []
    for row in sorted(bank_rows, key=lambda r: r["date"]):
        best = None
        for e in free:
            if abs(e["amount"] - abs(row["amount"])) > 0.005:
                continue
            gap = _days_apart(e["date"], row["date"])
            if gap <= MATCH_WINDOW_DAYS and (best is None or gap < best[0]):
                best = (gap, e)
        if best:
            free.remove(best[1])
            pairs.append((best[1], [row]))
        else:
            unmatched_bank.append(row)

    for e in sorted(free, key=lambda e: e["date"]):
        nearby = [r for r in unmatched_bank if _days_apart(e["date"], r["date"]) <= MATCH_WINDOW_DAYS]
        by_merchant = {}
        for r in nearby:
            by_merchant.setdefault(merchant_key(r["description"]), []).append(r)
        best = None
        for group in by_merchant.values():
            for size in (2, 3):
                for combo in itertools.combinations(group, size):
                    if abs(sum(abs(r["amount"]) for r in combo) - e["amount"]) > 0.005:
                        continue
                    spread = sum(_days_apart(e["date"], r["date"]) for r in combo)
                    if best is None or spread < best[0]:
                        best = (spread, combo)
        if best:
            free.remove(e)
            pairs.append((e, list(best[1])))
            for r in best[1]:
                unmatched_bank.remove(r)
    return pairs, unmatched_bank, free


def _match(bank_rows, logged):
    """pair_up without the pairs: (unmatched_bank_rows, unmatched_logged_rows)."""
    _, unmatched_bank, free = pair_up(bank_rows, logged)
    return unmatched_bank, free


def reconcile(user_id, bank_rows, account):
    """Compare parsed bank rows against this user's logged expenses for one
    account ("cash" = checking/debit, "card" = credit card)."""
    start = min(r["date"] for r in bank_rows)
    end = max(r["date"] for r in bank_rows)
    pad = timedelta(days=MATCH_WINDOW_DAYS)
    lo, hi = (start - pad).isoformat(), (end + pad).isoformat()

    in_scope = [
        e for e in database.get_all_expenses(user_id)
        if (e["account"] == "card") == (account == "card") and lo <= e["date"] <= hi
    ]
    logged_out = [e for e in in_scope if e["type"] == "expense"]
    logged_in = [e for e in in_scope if e["type"] == "income"]

    bank_out = [r for r in bank_rows if r["amount"] < 0]
    # Money coming in on a card is payments/refunds, which aren't logged anywhere.
    bank_in = [] if account == "card" else [r for r in bank_rows if r["amount"] > 0]
    missing_out, extra_out = _match(bank_out, logged_out)
    missing_in, extra_in = _match(bank_in, logged_in)

    def shape(r):
        return {"date": r["date"].isoformat(), "description": r["description"], "amount": round(abs(r["amount"]), 2)}

    def logged_shape(e):
        return {
            "date": e["date"], "merchant": e["merchant"], "description": e["description"],
            "amount": round(e["amount"], 2),
        }

    # Only logged items inside the file's own date range count as "not on the
    # statement" — the padding above exists just to let edge rows find a match.
    in_range = lambda e: start.isoformat() <= e["date"] <= end.isoformat()
    return {
        "range": {"start": start.isoformat(), "end": end.isoformat()},
        "bank_rows": len(bank_rows),
        "matched": len(bank_out) - len(missing_out) + len(bank_in) - len(missing_in),
        "not_logged_out": [shape(r) for r in sorted(missing_out, key=lambda r: r["date"], reverse=True)],
        "not_logged_in": [shape(r) for r in sorted(missing_in, key=lambda r: r["date"], reverse=True)],
        "not_on_statement": [logged_shape(e) for e in extra_out if in_range(e)],
        "totals": {
            "bank_out": round(sum(-r["amount"] for r in bank_out), 2),
            "bank_in": round(sum(r["amount"] for r in bank_in), 2),
            "logged_out": round(sum(e["amount"] for e in logged_out if in_range(e)), 2),
            "logged_in": round(sum(e["amount"] for e in logged_in if in_range(e)), 2),
        },
    }
