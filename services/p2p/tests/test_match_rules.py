"""P3.2: the three-way match rule in plain code (check.three_way_match; owner decisions 28 Nov: exact quantity,
unit price and GST; grand total within Rs 1). No database."""
from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest

from app.tools import check as CHECK

ONE = D("1")


def po(qty="2", price="75000.00", gst="18.00", total="177000.00", line_no=1):
    return NS(line_no=line_no, quantity=D(qty), unit_price=D(price), gst_percent=D(gst), total_incl_gst=D(total))


def inv(qty="2.000", price="75000.00", gst="18.00", line_no=1):
    return NS(line_no=line_no, quantity=D(qty), unit_price=D(price), gst_percent=D(gst))


def got(received="2", ordered="2", condition="ok", line_no=1):
    return NS(line_no=line_no, quantity_received=D(received), quantity_ordered=D(ordered), condition=condition)


def run(po_lines=None, inv_lines=None, d_lines=None, grand="177000.00", basis="po_qty", tolerance=ONE):
    return CHECK.three_way_match(po_lines or [po()], inv_lines if inv_lines is not None else [inv()],
                                 d_lines or [got()], grand_total=D(grand) if grand is not None else None,
                                 tolerance=tolerance, basis=basis)


def fields(diffs):
    return [d["field"] for d in diffs]


def test_everything_matches():
    assert run() == (True, [])


@pytest.mark.parametrize("grand, ok", [("177001.00", True), ("176999.00", True), ("177001.01", False),
                                       ("176998.99", False)])
def test_grand_total_within_one_rupee(grand, ok):
    passed, diffs = run(grand=grand)
    assert passed is ok
    if not ok:
        assert diffs == [{"line_no": None, "field": "grand_total", "po": "177000", "invoice": grand, "received": None}]


def test_price_and_gst_must_be_exact():
    passed, diffs = run(inv_lines=[inv(price="75000.01", gst="5.00")], grand="157500.01")
    assert not passed
    assert fields(diffs) == ["unit_price", "gst_percent", "grand_total"]
    price = diffs[0]
    assert (price["po"], price["invoice"], price["received"]) == ("75000", "75000.01", None)


def test_invoice_quantity_must_equal_po_and_received():
    passed, diffs = run(inv_lines=[inv(qty="3")], grand="265500.00")
    assert fields(diffs) == ["quantity", "grand_total"]
    assert (diffs[0]["po"], diffs[0]["invoice"], diffs[0]["received"]) == ("2", "3", "2")


def test_short_delivery_invoiced_in_full_is_a_received_difference():
    passed, diffs = run(d_lines=[got(received="1", condition="short")])
    assert not passed and fields(diffs) == ["quantity_received"]
    assert (diffs[0]["po"], diffs[0]["invoice"], diffs[0]["received"]) == ("2", "2", "1")


def test_after_close_undelivered_the_received_quantity_is_expected():
    d_lines = [got(received="1", condition="short")]
    # the vendor's corrected invoice for the 1 received: 75,000 + 18% = 88,500
    assert run(inv_lines=[inv(qty="1")], d_lines=d_lines, grand="88500.00", basis="received_qty") == (True, [])
    # without the agent's decision the same invoice differs from the PO quantity
    passed, diffs = run(inv_lines=[inv(qty="1")], d_lines=d_lines, grand="88500.00")
    assert fields(diffs) == ["quantity", "grand_total"]


@pytest.mark.parametrize("condition", ["damaged", "wrong_item"])
def test_damaged_or_wrong_item_is_a_difference(condition):
    passed, diffs = run(d_lines=[got(condition=condition)])
    assert not passed and diffs == [{"line_no": 1, "field": "condition", "po": "ok", "invoice": None,
                                     "received": condition}]


def test_every_invoice_line_maps_to_a_po_line():
    passed, diffs = run(inv_lines=[inv(), inv(line_no=2, qty="1", price="500.00")], grand="177590.00")
    assert fields(diffs) == ["line_not_on_po", "grand_total"]
    passed, diffs = run(inv_lines=[])
    assert fields(diffs) == ["line_missing"]


def test_missing_values_are_differences():
    passed, diffs = run(inv_lines=[NS(line_no=1, quantity=None, unit_price=None, gst_percent=None)], grand=None)
    assert fields(diffs) == ["quantity", "unit_price", "gst_percent", "grand_total"]


@pytest.mark.parametrize("typed, number", [
    ("ft12", "FT0000012"), ("EX0000003", "EX0000003"), ("ex 7", "EX0000007"), ("2534", "RT0002534"),
    ("#/p2p-tickets/RT0002534", "RT0002534"), ("http://localhost:8080/#/p2p-tickets/ex0000004", "EX0000004"),
    ("http://localhost:8080/#/my-requests/RT0002534/", "RT0002534"), ("#/p2p-tickets", None), ("XY12", None)])
def test_ticket_numbers_and_pasted_links(typed, number):
    from app.tickets.views import normalise_number
    assert normalise_number(typed) == number


def test_difference_text_names_the_expected_quantity_after_close_undelivered():
    """basis received_qty: the expected quantity and total are named (stored rows are read as they are)."""
    passed, diffs = run(inv_lines=[inv(qty="2")], d_lines=[got(received="1", condition="short")],
                        grand="177000.00", basis="received_qty")
    assert [CHECK.difference_text(d, "received_qty") for d in diffs] == [
        "Line 1 quantity: expected 1 (PO 2, 1 closed), invoice 2, received 1",
        "Grand total (incl. GST): expected ₹88,500 (for the quantity received), invoice ₹1,77,000"]
    # the same stored row read with the old basis keeps the old wording
    assert CHECK.difference_text(diffs[0]) == "Line 1 quantity: PO 2, invoice 2, received 1"


def test_difference_text_in_words():
    assert CHECK.difference_text({"line_no": 1, "field": "unit_price", "po": "88001", "invoice": "75000",
                                  "received": None}) == "Line 1 unit price (excl. GST): PO ₹88,001, invoice ₹75,000"
    assert CHECK.difference_text({"line_no": 1, "field": "quantity_received", "po": "2", "invoice": "2",
                                  "received": "1"}) == "Line 1 quantity received: PO 2, invoice 2, received 1"
    assert CHECK.difference_text({"line_no": None, "field": "grand_total", "po": "207682.36", "invoice": "177000",
                                  "received": None}) == "Grand total (incl. GST): PO ₹2,07,682.36, invoice ₹1,77,000"
    assert CHECK.difference_text({"line_no": 1, "field": "condition", "po": "ok", "invoice": None,
                                  "received": "wrong_item"}) == "Line 1 condition: PO ok, received wrong item"
