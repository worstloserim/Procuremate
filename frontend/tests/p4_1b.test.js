// node --test: P4.1 manual-test fixes (owner, 29 Nov): Indian-format commas in money inputs, and the Record payment
// amount that follows the net payable until the agent types in it.
import { test } from "node:test";
import assert from "node:assert/strict";
import { MONEY_HINT, moneyValue, parseMoney } from "../src/lib/money.js";
import { adjustmentProblem, amountDiffers, paymentProblem, prefilledAmount } from "../src/lib/p2p.js";

test("Indian-format commas are accepted and removed", () => {
  assert.deepEqual(parseMoney("15,000"), { value: "15000", problem: null });
  assert.deepEqual(parseMoney("1,67,000"), { value: "167000", problem: null });
  assert.deepEqual(parseMoney("2,07,682.36"), { value: "207682.36", problem: null });
  assert.deepEqual(parseMoney(" 177000.5 "), { value: "177000.5", problem: null });
  assert.deepEqual(parseMoney("12,00,000.00"), { value: "1200000.00", problem: null });
  assert.equal(moneyValue("1,500"), "1500");
});

test("anything else that is not an amount is refused with a clear message", () => {
  for (const bad of ["abc", "15,000abc", "₹15,000", "-500", "1.234", "15 000", "1,,000", ",500", "500,", "1,.5",
    "1e5", "."]) {
    assert.deepEqual(parseMoney(bad), { value: null, problem: MONEY_HINT }, bad);
  }
  assert.deepEqual(parseMoney(""), { value: null, problem: null });          // empty: "give an amount" elsewhere
  assert.match(MONEY_HINT, /15,000 or 2,07,682.36/);
});

test("the payment and adjustment checks use the same parsing", () => {
  const fin = { payable: { gross: "207682.36", net: "207682.36", deductions: "0.00" }, match_passed: true,
    invoice_date: "2026-11-28" };
  const form = { paidOn: "2026-11-29", amount: "2,07,682.36", utr: "SBIN000123456", reason: "", note: "" };
  assert.equal(paymentProblem(form, fin, "2026-11-29"), null);
  assert.ok(!amountDiffers("2,07,682.36", "207682.36"));
  assert.ok(amountDiffers("2,07,000", "207682.36"));
  assert.equal(paymentProblem({ ...form, amount: "2,07,682.37" }, fin, "2026-11-29"),
    "Amount paid cannot be more than the invoice total ₹2,07,682.36.");
  assert.equal(paymentProblem({ ...form, amount: "two lakh" }, fin, "2026-11-29"), `Amount paid: ${MONEY_HINT}`);
  assert.equal(adjustmentProblem("1,500", 3000, "TDS 1%"), null);
  assert.equal(adjustmentProblem("3,000.01", 3000, "TDS 1%"), "At most ₹3,000.");
  assert.equal(adjustmentProblem("15k", 3000, "TDS 1%"), MONEY_HINT);
});

test("the prefilled amount follows the net until the agent types", () => {
  assert.equal(prefilledAmount("177000.00", false, "175230.00"), "175230.00");   // a deduction was added
  assert.equal(prefilledAmount("175230.00", false, "177000.00"), "177000.00");   // and withdrawn again
  assert.equal(prefilledAmount("1,70,000", true, "175230.00"), "1,70,000");      // the agent's own amount stays
  assert.equal(prefilledAmount("x", false, undefined), "");
  // so the "Why it differs" box does not appear by mistake
  assert.ok(!amountDiffers(prefilledAmount("177000.00", false, "175230.00"), "175230.00"));
});
