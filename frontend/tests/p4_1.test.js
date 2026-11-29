// node --test: P4.1 payment and close (owner decisions 29 Nov): the FT pill, the payable lines, the Record payment
// rules (same as P2P), the Payments due filter, the Home payment cards and the vendor rating text.
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  TICKET_TYPES, PAYMENTS_DUE, adjustmentLabel, adjustmentProblem, amountDiffers, payableLines, paymentDueText,
  paymentProblem, paymentStateLabel, paymentTone, ratingText, ticketQuery, utrProblem, canReassignTicket, reassignHint,
} from "../src/lib/p2p.js";
import { ATTENTION_LABELS, attentionText, overduePayments, paymentsDueSoon } from "../src/lib/home.js";

const AGENT = ["finance_support_agent"];
const late = { gross: "177000.00", taxable: "150000.00", days_late: 4, rate: "0.50", cap_pct: "10.00",
  penalty: "3000.00", waived: "1000.00", penalty_deducted: "2000.00", deductions: "1500.00", net: "173500.00",
  received_date: "2026-12-11", deliver_by: "2026-12-05", grace_days: 2 };
const onTime = { ...late, days_late: 0, penalty: "0.00", waived: "0.00", deductions: "0.00", net: "177000.00",
  received_date: "2026-11-28" };

test("the FT pill: Ready for payment, Due soon, Overdue, Paid", () => {
  assert.deepEqual(["ready", "due_soon", "overdue", "paid"].map(paymentStateLabel),
    ["Ready for payment", "Due soon", "Overdue", "Paid"]);
  assert.deepEqual(["ready", "due_soon", "overdue", "paid"].map(paymentTone), ["ok", "warn", "bad", "ok"]);
  assert.equal(paymentStateLabel("waiting"), "Waiting for the match");
});

test("payable lines name the penalty days, rate, cap and base; net last", () => {
  const rows = payableLines(late);
  assert.equal(rows[0].label, "Gross (invoice incl. GST)");
  assert.match(rows[1].label, /4 days × 0.5%\/day, max 10%, on ₹1,50,000 excl. GST/);
  assert.equal(rows[1].value, "− ₹3,000");
  assert.deepEqual(rows.slice(2).map((r) => r.label), ["Penalty waived", "Other deductions", "Net payable"]);
  assert.equal(rows.at(-1).value, "₹1,73,500");
  assert.ok(rows.at(-1).strong);
  const plain = payableLines(onTime);
  assert.equal(plain[1].value, "none");
  assert.match(plain[1].label, /delivered 28 Nov 2026, Deliver by 05 Dec 2026 \+ 2 grace days/);
  assert.equal(plain.length, 3);
});

test("UTR: letters and digits, 6 to 30", () => {
  assert.equal(utrProblem("SBIN000123456"), null);
  assert.ok(utrProblem(""));
  assert.ok(utrProblem("UTR12"));
  assert.ok(utrProblem("UTR-123456"));
  assert.ok(utrProblem("a".repeat(31)));
});

test("Record payment rules match P2P", () => {
  const fin = { payable: onTime, match_passed: true, invoice_date: "2026-11-28" };
  const ok = { paidOn: "2026-11-29", amount: "177000", utr: "SBIN000123456", reason: "", note: "" };
  assert.equal(paymentProblem(ok, fin, "2026-11-29"), null);
  assert.match(paymentProblem({ ...ok, paidOn: "2026-11-30" }, fin, "2026-11-29"), /future/);
  assert.match(paymentProblem({ ...ok, paidOn: "2026-11-27" }, fin, "2026-11-29"), /before the invoice date/);
  assert.match(paymentProblem({ ...ok, amount: "177000.01" }, fin, "2026-11-29"), /more than the invoice total/);
  assert.match(paymentProblem({ ...ok, amount: "176000" }, fin, "2026-11-29"), /give a reason/);
  assert.equal(paymentProblem({ ...ok, amount: "176000", reason: "held back" }, fin, "2026-11-29"), null);
  const notPassed = { ...fin, match_passed: false };
  assert.match(paymentProblem(ok, notPassed, "2026-11-29"), /Match not passed/);
  assert.equal(paymentProblem({ ...ok, note: "credit note CN-7" }, notPassed, "2026-11-29"), null);
  // a deduction is enough when the match did not pass (no note needed)
  const deducted = { ...notPassed, payable: { ...onTime, deductions: "100.00", net: "176900.00" } };
  assert.equal(paymentProblem({ ...ok, amount: "176900" }, deducted, "2026-11-29"), null);
  assert.match(paymentProblem(ok, deducted, "2026-11-29"), /differs from the net payable ₹1,76,900/);
  assert.ok(amountDiffers("177000", "176900.00"));
  assert.ok(!amountDiffers("177000.00", "177000"));
  assert.equal(paymentProblem(ok, { payable: null }), "Not ready for payment yet.");
});

test("waiver and deduction amounts", () => {
  assert.equal(adjustmentProblem("1000", 3000, "goodwill"), null);
  assert.match(adjustmentProblem("3000.01", 3000, "goodwill"), /At most ₹3,000/);
  assert.ok(adjustmentProblem("0", 3000, "goodwill"));
  assert.ok(adjustmentProblem("100", 3000, " "));
  assert.equal(adjustmentLabel("penalty_waiver"), "Penalty waived");
});

test("the Payments due filter asks P2P for payments_due, only for finance agents", () => {
  assert.ok(TICKET_TYPES.some((o) => o.value === PAYMENTS_DUE && o.label === "Payments due"));
  assert.equal(ticketQuery({ type: PAYMENTS_DUE }, AGENT), "/tickets?payments_due=true");
  assert.equal(ticketQuery({ type: PAYMENTS_DUE, mine: true }, AGENT), "/tickets?payments_due=true&mine=true");
  assert.equal(ticketQuery({ type: PAYMENTS_DUE }, ["procurement"]), "/tickets");
  assert.equal(ticketQuery({ type: "finance_tracking" }, AGENT), "/tickets?type=finance_tracking");
});

test("Home payment cards and the overdue flag", () => {
  const list = [{ ticket_number: "FT1", payment_state: "due_soon" }, { ticket_number: "FT2", payment_state: "overdue" },
    { ticket_number: "FT3", payment_state: "ready" }];
  assert.deepEqual(paymentsDueSoon(list).map((t) => t.ticket_number), ["FT1"]);
  assert.deepEqual(overduePayments(list).map((t) => t.ticket_number), ["FT2"]);
  assert.ok(ATTENTION_LABELS.payment_overdue);
  assert.equal(attentionText(["payment_overdue"]), "Payment overdue: pay and record it");
  assert.equal(paymentDueText({ due_date: "2026-12-28", net: "14160.00", payment_state: "due_soon" }),
    "due 28 Dec 2026 · ₹14,160 · Due soon");
});

test("vendor rating text", () => {
  assert.equal(ratingText("5.0"), "5.0 / 5");
  assert.equal(ratingText("3"), "3.0 / 5");
  assert.equal(ratingText(null), "No rating yet");
});

test("Reassign box: open RT, or open FT of a closed request (owner decision 29 Nov)", () => {
  assert.equal(canReassignTicket({ ticket_type: "finance_tracking", status: "in_progress", reassignable: true }), true);
  assert.equal(canReassignTicket({ ticket_type: "finance_tracking", status: "in_progress", reassignable: false }), false);
  assert.equal(canReassignTicket({ ticket_type: "rt", status: "closed", reassignable: false }), false);
  assert.equal(canReassignTicket({ ticket_type: "rt", status: "in_progress" }), true);        // older answer
  assert.equal(canReassignTicket({ ticket_type: "exception", status: "in_progress" }), false);
  assert.match(reassignHint({ ticket_type: "finance_tracking" }), /new agent records the payment/);
  assert.equal(reassignHint({ ticket_type: "rt" }), null);
});
