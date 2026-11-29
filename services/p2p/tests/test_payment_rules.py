"""P4.1: the payable rules in plain code (check.py; docs/P2P_DESIGN.md stages 11-12, section 6; owner decisions
29 Nov). No database."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from app.settings import get_settings
from app.supervisor import payments as PAY
from app.tools import check as CHECK

D = Decimal


def test_days_late_counts_after_deliver_by_plus_grace():
    deliver_by = date(2026, 12, 5)
    assert CHECK.days_late(date(2026, 12, 1), deliver_by, 2) == 0          # early
    assert CHECK.days_late(date(2026, 12, 7), deliver_by, 2) == 0          # on the last grace day
    assert CHECK.days_late(date(2026, 12, 8), deliver_by, 2) == 1          # the day after Deliver by + grace
    assert CHECK.days_late(date(2026, 12, 15), deliver_by, 0) == 10


def test_penalty_on_the_invoice_taxable_value_capped_and_rounded_to_the_rupee():
    # D1: % of the invoice taxable value (excl. GST)
    assert CHECK.penalty_amount(D("150000"), D("0.5"), D("10"), 4) == D("3000.00")
    assert CHECK.penalty_amount(D("150000"), D("0.5"), D("10"), 30) == D("15000.00")   # capped at 10%
    assert CHECK.penalty_amount(D("12345.67"), D("0.5"), D("10"), 1) == D("62.00")     # 61.73 -> 62
    assert CHECK.penalty_amount(D("150000"), D("0.5"), D("10"), 0) == D("0.00")


def test_payable_net_waivers_and_deductions():
    p = CHECK.payable(gross=D("177000"), taxable=D("150000"), rate=D("0.5"), cap_pct=D("10"), days=4)
    assert (p.penalty, p.penalty_deducted, p.net) == (D("3000.00"), D("3000.00"), D("174000.00"))
    p = CHECK.payable(gross=D("177000"), taxable=D("150000"), rate=D("0.5"), cap_pct=D("10"), days=4,
                      waived=D("1000"), deductions=D("1500"))
    assert (p.waived, p.penalty_deducted, p.deductions, p.net) == (D("1000.00"), D("2000.00"), D("1500.00"),
                                                                   D("173500.00"))
    # a waiver can never be more than the penalty; the net never goes below 0
    p = CHECK.payable(gross=D("1000"), taxable=D("800"), rate=D("1"), cap_pct=D("10"), days=1, waived=D("50"),
                      deductions=D("5000"))
    assert (p.penalty, p.waived, p.net) == (D("8.00"), D("8.00"), D("0.00"))


def test_paise_are_kept_on_the_gross():
    p = CHECK.payable(gross=D("207682.36"), taxable=D("176002"), rate=D("0.5"), cap_pct=D("10"), days=0)
    assert p.net == D("207682.36")


def test_utr_letters_and_digits_6_to_30():
    assert CHECK.utr_ok("UTR123") and CHECK.utr_ok("HDFC0000123456789") and CHECK.utr_ok("a" * 30)
    for bad in ("", None, "UTR12", "a" * 31, "UTR 123456", "UTR-123456", "UTR/12345"):
        assert not CHECK.utr_ok(bad), bad


def test_vendor_rating_formula():
    """D2: 1 + 4 x (0.5 on time + 0.3 first match passed + 0.2 (1 - min(1, exceptions / orders))), one decimal."""
    assert CHECK.vendor_rating(0, 0, 0, 0) is None                         # no paid order yet
    assert CHECK.vendor_rating(1, 1, 1, 0) == D("5.0")
    assert CHECK.vendor_rating(3, 3, 0, 3) == D("3.0")                     # on time, every first match failed
    assert CHECK.vendor_rating(1, 0, 0, 1) == D("1.0")
    # 0.5 x 3/4 = 0.375; 0.3 x 2/4 = 0.15; 0.2 x (1 - 1/4) = 0.15 -> 1 + 4 x 0.675 = 3.7
    assert CHECK.vendor_rating(4, 3, 2, 1) == D("3.7")
    assert CHECK.vendor_rating(1, 1, 1, 5) == D("4.2")                     # exceptions count at most 1 per order


def test_timers_follow_time_scale_and_ist_days():
    """The overdue alert is the start of the day AFTER the due date in India; TIME_SCALE shortens the wait."""
    start = PAY._ist_start(date(2026, 12, 29))
    assert start.isoformat() == "2026-12-29T00:00:00+05:30"
    now = datetime(2026, 11, 29, 6, 0, tzinfo=timezone.utc)
    real = get_settings().model_copy(update={"time_scale": 1.0})
    demo = get_settings().model_copy(update={"time_scale": 1440.0})
    assert PAY._scaled(start, now, real) == start
    assert PAY._scaled(start, now, demo) == now + (start - now) / 1440
    assert PAY._scaled(now - timedelta(days=1), now, real) == now               # never in the past
