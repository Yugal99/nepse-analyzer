"""NEPSE secondary-market transaction costs and capital gains tax.

Rates as published by SEBON/NEPSE (broker commission slabs effective 2024). Rates change with
budgets and SEBON directives — VERIFY against your latest broker bill and edit this table.
"""
from __future__ import annotations

from dataclasses import dataclass

# (upper bound of transaction amount in Rs, commission rate)
COMMISSION_SLABS: list[tuple[float, float]] = [
    (50_000, 0.0036),
    (500_000, 0.0033),
    (2_000_000, 0.0031),
    (10_000_000, 0.0027),
    (float("inf"), 0.0024),
]
MIN_COMMISSION = 10.0
SEBON_FEE_RATE = 0.00015
DP_CHARGE = 25.0  # per scrip per settlement day
CGT_LONG = 0.05   # individual, held > 365 days
CGT_SHORT = 0.075 # individual, held <= 365 days
LONG_TERM_DAYS = 365


def commission(amount: float) -> float:
    for limit, rate in COMMISSION_SLABS:
        if amount <= limit:
            return round(max(amount * rate, MIN_COMMISSION), 2)
    raise AssertionError("unreachable")


@dataclass
class Bill:
    amount: float
    commission: float
    sebon_fee: float
    dp_charge: float

    @property
    def fees(self) -> float:
        return round(self.commission + self.sebon_fee + self.dp_charge, 2)


def bill(quantity: float, price: float) -> Bill:
    amount = round(quantity * price, 2)
    return Bill(amount, commission(amount), round(amount * SEBON_FEE_RATE, 2), DP_CHARGE)


def buy_total(quantity: float, price: float) -> float:
    b = bill(quantity, price)
    return round(b.amount + b.fees, 2)


def sell_net_before_tax(quantity: float, price: float) -> float:
    b = bill(quantity, price)
    return round(b.amount - b.fees, 2)


def capital_gains_tax(gain: float, holding_days: int) -> float:
    if gain <= 0:
        return 0.0
    rate = CGT_LONG if holding_days > LONG_TERM_DAYS else CGT_SHORT
    return round(gain * rate, 2)
