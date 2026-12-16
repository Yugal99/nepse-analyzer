"""Portfolio maths: holdings, WACC, realized/unrealized P&L, CGT, bonus suggestions.

Cost-basis convention follows MeroShare/CDSC: weighted average cost (WACC) per scrip.
Bonus shares enter at Rs 100 (face value); IPO/right/FPO at issue price without commission.
Holding period for CGT is tracked per lot, consumed FIFO.
"""
from __future__ import annotations

import datetime as dt
import math
from collections import deque
from dataclasses import dataclass, field
from typing import Iterable, Protocol

from app.portfolio import costs

FACE_VALUE = 100.0
NO_FEE_TYPES = {"IPO", "FPO", "RIGHT", "BONUS", "AUCTION", "MERGER_IN"}


class TxnLike(Protocol):
    date: dt.date
    symbol: str
    type: str
    quantity: float
    price: float
    commission: float | None
    sebon_fee: float | None
    dp_charge: float | None


@dataclass
class Lot:
    date: dt.date
    qty: float


@dataclass
class Position:
    symbol: str
    quantity: float = 0.0
    total_cost: float = 0.0
    lots: deque = field(default_factory=deque)
    realized: float = 0.0
    tax_paid: float = 0.0
    dividends: float = 0.0
    ltp: float | None = None
    missing_price: bool = False

    @property
    def wacc(self) -> float:
        return self.total_cost / self.quantity if self.quantity else 0.0

    @property
    def market_value(self) -> float | None:
        return None if self.ltp is None else self.quantity * self.ltp

    @property
    def unrealized(self) -> float | None:
        """If sold at LTP today: net proceeds after fees minus cost (before CGT)."""
        if self.ltp is None or not self.quantity:
            return None
        return costs.sell_net_before_tax(self.quantity, self.ltp) - self.total_cost

    @property
    def unrealized_pct(self) -> float | None:
        u = self.unrealized
        return None if u is None or not self.total_cost else u / self.total_cost * 100

    @property
    def first_acquired(self) -> dt.date | None:
        return self.lots[0].date if self.lots else None


@dataclass
class RealizedTrade:
    date: dt.date
    symbol: str
    quantity: float
    proceeds: float
    cost: float
    gain: float
    tax: float
    net: float


def _fees(t: TxnLike) -> float:
    if t.type in NO_FEE_TYPES:
        return 0.0
    if t.commission is not None or t.sebon_fee is not None or t.dp_charge is not None:
        return (t.commission or 0) + (t.sebon_fee or 0) + (t.dp_charge or 0)
    return costs.bill(t.quantity, t.price).fees


def build(
    txns: Iterable[TxnLike],
    ltp: dict[str, float] | None = None,
    dividends: dict[str, float] | None = None,
) -> tuple[dict[str, Position], list[RealizedTrade]]:
    ltp = ltp or {}
    positions: dict[str, Position] = {}
    realized: list[RealizedTrade] = []
    order = {"BUY": 0, "IPO": 0, "FPO": 0, "RIGHT": 0, "AUCTION": 0, "MERGER_IN": 0, "BONUS": 1, "MERGER_OUT": 2, "SELL": 3}
    for t in sorted(txns, key=lambda x: (x.date, order.get(x.type, 5))):
        p = positions.setdefault(t.symbol, Position(t.symbol))
        price = t.price if t.price else (FACE_VALUE if t.type in {"BONUS", "IPO", "RIGHT", "FPO"} else 0.0)
        if t.type in {"BUY", "IPO", "FPO", "RIGHT", "BONUS", "AUCTION", "MERGER_IN"}:
            if t.type in {"BUY", "AUCTION"} and not t.price:
                p.missing_price = True
            p.total_cost += t.quantity * price + _fees(t)
            p.quantity += t.quantity
            p.lots.append(Lot(t.date, t.quantity))
        elif t.type in {"SELL", "MERGER_OUT"}:
            qty = min(t.quantity, p.quantity)
            if qty <= 0:
                continue
            wacc = p.wacc
            cost = wacc * qty
            if t.type == "SELL":
                proceeds = t.quantity * t.price - _fees(t)
                per_share_net = proceeds / t.quantity if t.quantity else 0
                tax = 0.0
                remaining = qty
                while remaining > 1e-9 and p.lots:  # FIFO for holding period
                    lot = p.lots[0]
                    take = min(lot.qty, remaining)
                    gain_piece = (per_share_net - wacc) * take
                    tax += costs.capital_gains_tax(gain_piece, (t.date - lot.date).days)
                    lot.qty -= take
                    remaining -= take
                    if lot.qty <= 1e-9:
                        p.lots.popleft()
                gain = proceeds - cost
                p.realized += gain - tax
                p.tax_paid += tax
                realized.append(RealizedTrade(t.date, t.symbol, qty, round(proceeds, 2), round(cost, 2),
                                              round(gain, 2), round(tax, 2), round(gain - tax, 2)))
            else:  # merger/swap out: remove at cost, no gain
                remaining = qty
                while remaining > 1e-9 and p.lots:
                    take = min(p.lots[0].qty, remaining)
                    p.lots[0].qty -= take
                    remaining -= take
                    if p.lots[0].qty <= 1e-9:
                        p.lots.popleft()
            p.total_cost -= cost
            p.quantity -= qty
            if p.quantity <= 1e-9:
                p.quantity, p.total_cost = 0.0, 0.0
    for sym, p in positions.items():
        p.ltp = ltp.get(sym)
        p.dividends = (dividends or {}).get(sym, 0.0)
    return positions, realized


def quantity_on(txns: Iterable[TxnLike], symbol: str, on: dt.date) -> float:
    """Holding of `symbol` at end of `on` (for bonus entitlement on book-closure date)."""
    q = 0.0
    for t in txns:
        if t.symbol != symbol or t.date > on:
            continue
        if t.type in {"SELL", "MERGER_OUT"}:
            q -= t.quantity
        else:
            q += t.quantity
    return max(q, 0.0)


def bonus_entitlement(quantity: float, bonus_pct: float) -> float:
    """CDSC credits whole shares; fractions are typically settled separately."""
    return float(math.floor(quantity * bonus_pct / 100 + 1e-9))


def summary(positions: dict[str, Position], realized: list[RealizedTrade]) -> dict:
    open_pos = [p for p in positions.values() if p.quantity > 0]
    invested = sum(p.total_cost for p in open_pos)
    value = sum(p.market_value or 0 for p in open_pos)
    unreal = sum(p.unrealized or 0 for p in open_pos)
    return {
        "holdings": len(open_pos),
        "invested": round(invested, 2),
        "market_value": round(value, 2),
        "unrealized": round(unreal, 2),
        "unrealized_pct": round(unreal / invested * 100, 2) if invested else 0.0,
        "realized": round(sum(r.net for r in realized), 2),
        "tax_paid": round(sum(r.tax for r in realized), 2),
        "dividends": round(sum(p.dividends for p in positions.values()), 2),
    }
