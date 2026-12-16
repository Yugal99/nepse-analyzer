import datetime as dt
from types import SimpleNamespace

import pytest

from app.portfolio import costs, importers
from app.portfolio import service as pf


def T(date, sym, typ, qty, price=0.0):
    return SimpleNamespace(date=dt.date.fromisoformat(date), symbol=sym, type=typ, quantity=qty, price=price,
                           commission=None, sebon_fee=None, dp_charge=None)


def test_commission_slabs_hand_calculated():
    # 100 × 500 = Rs 50,000 -> 0.36% = 180, SEBON 0.015% = 7.50, DP 25
    b = costs.bill(100, 500)
    assert (b.amount, b.commission, b.sebon_fee, b.dp_charge) == (50000, 180.0, 7.5, 25)
    assert costs.buy_total(100, 500) == 50212.5
    # Rs 1,00,000 -> 0.33%
    assert costs.commission(100_000) == 330.0
    # tiny trade -> minimum Rs 10
    assert costs.commission(1000) == 10.0
    assert costs.commission(25_000_000) == 60000.0


def test_cgt_rates():
    assert costs.capital_gains_tax(1000, 100) == 75.0
    assert costs.capital_gains_tax(1000, 400) == 50.0
    assert costs.capital_gains_tax(-500, 10) == 0


def test_wacc_with_bonus_and_ipo():
    txns = [T("2024-01-10", "ABC", "IPO", 10, 100), T("2024-02-01", "ABC", "BUY", 100, 500),
            T("2024-06-01", "ABC", "BONUS", 11, 0)]
    pos, _ = pf.build(txns, {"ABC": 600})
    p = pos["ABC"]
    assert p.quantity == 121
    expected_cost = 10 * 100 + costs.buy_total(100, 500) + 11 * 100
    assert p.total_cost == pytest.approx(expected_cost)
    assert p.wacc == pytest.approx(expected_cost / 121)
    assert p.unrealized == pytest.approx(costs.sell_net_before_tax(121, 600) - expected_cost)


def test_sell_realized_and_cgt_short_vs_long():
    txns = [T("2023-01-01", "X", "BUY", 100, 100), T("2024-06-01", "X", "BUY", 100, 200),
            T("2024-07-01", "X", "SELL", 150, 300)]
    pos, realized = pf.build(txns)
    r = realized[0]
    wacc = (costs.buy_total(100, 100) + costs.buy_total(100, 200)) / 200
    proceeds = costs.sell_net_before_tax(150, 300)
    assert r.cost == pytest.approx(wacc * 150, abs=0.01)
    assert r.gain == pytest.approx(proceeds - wacc * 150, abs=0.01)
    per_share_gain = proceeds / 150 - wacc
    # FIFO: first 100 shares long-term (5%), next 50 short-term (7.5%)
    assert r.tax == pytest.approx(per_share_gain * 100 * 0.05 + per_share_gain * 50 * 0.075, abs=0.05)
    assert pos["X"].quantity == 50
    assert pos["X"].wacc == pytest.approx(wacc)


def test_bonus_entitlement_and_quantity_on():
    txns = [T("2024-01-01", "A", "BUY", 155, 100), T("2024-03-01", "A", "SELL", 5, 120)]
    assert pf.quantity_on(txns, "A", dt.date(2024, 2, 1)) == 155
    assert pf.quantity_on(txns, "A", dt.date(2024, 3, 1)) == 150
    assert pf.bonus_entitlement(150, 10) == 15
    assert pf.bonus_entitlement(155, 10) == 15  # fractions not credited


def test_import_generic():
    rows, warn = importers.parse_csv("date,symbol,type,quantity,price\n2024-01-15,nabil,BUY,100,512.5\n2024-01-16,X,FOO,1,1\n")
    assert len(rows) == 1 and rows[0]["symbol"] == "NABIL" and rows[0]["price"] == 512.5
    assert warn and "Row 3" in warn[0]


def test_import_meroshare():
    csv = (
        "S.N,Scrip,Transaction Date,Credit Quantity,Debit Quantity,Balance After Transaction,History Description\n"
        "1,NABIL,2024-01-10,10,-,10,INITIAL PUBLIC OFFERING\n"
        "2,NABIL,2024-02-10,50,-,60,ON-CR TD:123 TX:456 1301\n"
        "3,NABIL,2024-05-10,6,-,66,CA-Bonus 00001234 B-10.00%-2080-81\n"
        "4,NABIL,2024-06-10,-,20,46,ON-DR TD:789\n"
    )
    rows, warn = importers.parse_csv(csv)
    assert [r["type"] for r in rows] == ["IPO", "BUY", "BONUS", "SELL"]
    assert rows[0]["price"] == 100 and rows[1]["price"] == 0 and rows[3]["quantity"] == 20
    assert any("no price" in w for w in warn)
