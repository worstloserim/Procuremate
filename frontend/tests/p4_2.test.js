// node --test: P4.2 context builder texts (finance agents only): vendor history in the Finalise box, the past-mismatch
// warning in the Delivery and invoice panel, the last paid price next to the estimate, and the decision history.
import { test } from "node:test";
import assert from "node:assert/strict";
import { decisionLines, lastPaidText, mismatchWarning, vendorHistoryText } from "../src/lib/p2p.js";

test("vendor history line", () => {
  assert.equal(vendorHistoryText(null), null);
  assert.equal(vendorHistoryText({ paid_orders: 0, rating: null }), "Vendor history: no paid orders yet");
  assert.equal(
    vendorHistoryText({ paid_orders: 4, on_time: 3, first_match_passed: 3, exceptions: 1, rating: "4.2",
      mismatches_6m: 0 }),
    "Vendor history: 4 paid orders, 3 on time, 3 matched first time, 1 exception, rating 4.2 / 5");
  assert.equal(
    vendorHistoryText({ paid_orders: 1, on_time: 0, first_match_passed: 0, exceptions: 2, rating: "2.6",
      mismatches_6m: 2 }),
    "Vendor history: 1 paid order, 0 on time, 0 matched first time, 2 exceptions, 2 mismatches in 6 months, "
      + "rating 2.6 / 5");
});

test("past mismatch warning, only when there is one", () => {
  assert.equal(mismatchWarning(null), null);
  assert.equal(mismatchWarning({ vendor_code: "V0003", mismatches_6m: 0 }), null);
  assert.equal(
    mismatchWarning({ vendor_code: "V0003", mismatches_6m: 2, last_mismatch_at: "2026-10-12T09:30:00+00:00",
      months: 6 }),
    "Vendor V0003 had 2 mismatches on other requests in the last 6 months (last on 12 Oct 2026). "
      + "Check this invoice carefully; this is advice only.");
  assert.match(mismatchWarning({ vendor_code: "V9", mismatches_6m: 1 }), /^Vendor V9 had 1 mismatch on other/);
});

test("last paid price is information only", () => {
  assert.equal(lastPaidText([]), null);
  assert.equal(lastPaidText(undefined), null);
  assert.equal(lastPaidText([{ unit_price: "75000.00", vendor_code: "V0003", paid_on: "2026-11-20" }]),
    "Last paid price: ₹75,000 per unit excl. GST (V0003, paid 20 Nov 2026). For information; the estimate is "
      + "unchanged.");
  assert.match(lastPaidText([{ unit_price: "75000.00", vendor_code: "V0003", paid_on: "2026-11-20" },
    { unit_price: "72000.50", vendor_code: "V0001", paid_on: "2026-10-02" }]),
  /Earlier: ₹72,000\.5 \(V0001\)\. For information/);
});

test("decision lines keep P2P's order and add the reason", () => {
  const rows = decisionLines([
    { at: "2026-11-29T10:00:00+00:00", who: "Asha", by_type: "person", what: "Quote finalised: V0002",
      reason: "faster delivery" },
    { at: "2026-11-28T10:00:00+00:00", who: "", by_type: "bot", what: "Three-way match passed", reason: null },
  ]);
  assert.deepEqual(rows.map((r) => [r.who, r.what, r.reason]), [
    ["Asha", "Quote finalised: V0002", "Reason: faster delivery"],
    ["Bot", "Three-way match passed", null],
  ]);
  assert.deepEqual(decisionLines(null), []);
});
