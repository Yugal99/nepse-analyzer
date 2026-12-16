"""CSV import for transactions.

Two formats are auto-detected:

1. Generic (recommended — includes prices):
       date,symbol,type,quantity,price
       2025-01-15,NABIL,BUY,100,512.5
   type ∈ BUY, SELL, IPO, FPO, RIGHT, BONUS, AUCTION. Optional columns: commission, sebon_fee, dp_charge, note.

2. MeroShare "My Transaction History" export
   (columns: S.N, Scrip, Transaction Date, Credit Quantity, Debit Quantity,
    Balance After Transaction, History Description).
   That export has NO prices. IPO/bonus/right get Rs 100; secondary-market buys/sells are imported
   with price 0 and flagged — edit them in the Portfolio page (or use MeroShare "My Purchase Source").
"""
from __future__ import annotations

import csv
import io
import re
from typing import Any

from app.scrapers.base import parse_date, parse_num

VALID_TYPES = {"BUY", "SELL", "IPO", "FPO", "RIGHT", "BONUS", "AUCTION", "MERGER_IN", "MERGER_OUT"}
NEEDS_PRICE = "PRICE NEEDED"


def _norm(h: str) -> str:
    return re.sub(r"[^a-z]", "", h.lower())


def _meroshare_type(desc: str, credit: float, debit: float) -> str | None:
    d = desc.upper()
    if "INITIAL PUBLIC OFFERING" in d or re.search(r"\bIPO\b", d):
        return "IPO"
    if "FPO" in d or "FURTHER PUBLIC" in d:
        return "FPO"
    if "BONUS" in d or "CA-BONUS" in d:
        return "BONUS"
    if "RIGHT" in d:
        return "RIGHT"
    if "MERGER" in d or "CA-MERGE" in d:
        return "MERGER_IN" if credit else "MERGER_OUT"
    if credit and not debit:
        return "BUY"
    if debit and not credit:
        return "SELL"
    return None


def parse_csv(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Returns (transactions, warnings)."""
    text = text.lstrip("﻿")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return [], ["Empty file"]
    cols = {_norm(h): h for h in reader.fieldnames}
    out: list[dict[str, Any]] = []
    warnings: list[str] = []

    if {"scrip", "transactiondate", "creditquantity", "debitquantity"} <= cols.keys():
        for i, row in enumerate(reader, start=2):
            credit = parse_num(row[cols["creditquantity"]]) or 0.0
            debit = parse_num(row[cols["debitquantity"]]) or 0.0
            desc = row.get(cols.get("historydescription", ""), "") or ""
            date = parse_date(row[cols["transactiondate"]])
            t = _meroshare_type(desc, credit, debit)
            if not date or not t:
                warnings.append(f"Row {i}: skipped (unrecognised: {desc[:60]!r})")
                continue
            price = 100.0 if t in {"IPO", "BONUS", "RIGHT", "FPO"} else 0.0
            out.append({
                "date": date, "symbol": row[cols["scrip"]].strip().upper(), "type": t,
                "quantity": credit or debit, "price": price,
                "note": (NEEDS_PRICE + " · " if price == 0 and t in {"BUY", "SELL"} else "") + desc[:150],
            })
        n = sum(1 for o in out if o["note"].startswith(NEEDS_PRICE))
        if n:
            warnings.append(f"{n} buy/sell rows have no price in the MeroShare export — please edit them.")
        return out, warnings

    required = {"date", "symbol", "type", "quantity"}
    if not required <= cols.keys():
        return [], [f"Unrecognised CSV header. Need {sorted(required)} (+ price), or a MeroShare export."]
    for i, row in enumerate(reader, start=2):
        t = (row[cols["type"]] or "").strip().upper()
        date = parse_date(row[cols["date"]])
        qty = parse_num(row[cols["quantity"]])
        if t not in VALID_TYPES or not date or not qty:
            warnings.append(f"Row {i}: skipped (bad type/date/quantity)")
            continue
        rec: dict[str, Any] = {
            "date": date, "symbol": row[cols["symbol"]].strip().upper(), "type": t, "quantity": qty,
            "price": parse_num(row.get(cols.get("price", ""), "")) or 0.0,
        }
        for opt in ("commission", "sebonfee", "dpcharge"):
            if opt in cols:
                v = parse_num(row[cols[opt]])
                if v is not None:
                    rec[{"sebonfee": "sebon_fee", "dpcharge": "dp_charge"}.get(opt, opt)] = v
        if "note" in cols:
            rec["note"] = row[cols["note"]]
        out.append(rec)
    return out, warnings

