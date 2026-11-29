// node --test: P3.2 display fixes after the manual test (owner, 29 Nov): resolved EX differences, the expected
// quantity after "Close undelivered quantity", grey flags on earlier invoices, plain link labels.
import { test } from "node:test";
import assert from "node:assert/strict";
import { exceptionDifferences, invoiceFlagLines, linkLabel, matchValue, splitInvoices } from "../src/lib/p2p.js";

test("an open EX shows its differences in red", () => {
  const d = exceptionDifferences({ status: "open", last_match: { round: 2 } });
  assert.deepEqual([d.mode, d.heading, d.className], ["open", "Differences (latest run, round 2)", "error-text small"]);
});

test("an EX resolved by the match: 'Resolved: the match passed on <date>' and grey earlier runs", () => {
  const d = exceptionDifferences({ status: "resolved", resolution: "match_passed", resolved_at: "2026-11-29T10:00:00Z" },
    (iso) => iso.slice(0, 10));
  assert.equal(d.resolvedText, "Resolved: the match passed on 2026-11-29");
  assert.equal(d.heading, "Earlier runs");
  assert.equal(d.className, "muted small");
});

test("an EX closed by the agent keeps the last differences, in grey, as 'Differences when closed'", () => {
  const d = exceptionDifferences({ status: "resolved", resolution: "agent_resolved" });
  assert.deepEqual([d.mode, d.heading, d.className], ["agent", "Differences when closed", "muted small"]);
});

test("after Close undelivered quantity the PO column names what is expected", () => {
  assert.equal(matchValue({ field: "quantity", po: "2", expected: "1", closed: "1" }, "po"),
    "expected 1 (PO 2, 1 closed)");
  assert.equal(matchValue({ field: "grand_total", po: "224000", expected: "112000" }, "po"),
    "expected ₹1,12,000 (PO ₹2,24,000)");
  assert.equal(matchValue({ field: "quantity", po: "2", expected: null }, "po"), "2");    // basis po_qty unchanged
  assert.equal(matchValue({ field: "quantity", invoice: "2", expected: "1" }, "invoice"), "2");
});

test("superseded and set-aside invoices: every flag grey, and listed under Earlier invoices", () => {
  const old = { invoice_id: "a", superseded: true, flags: ["bank_change_requested"], reviewed: false,
    flag_text: { bank_change_requested: "the vendor asks to change bank details" } };
  assert.deepEqual(invoiceFlagLines(old).map((l) => l.className), ["muted small"]);
  const live = { ...old, invoice_id: "b", superseded: false };
  assert.deepEqual(invoiceFlagLines(live).map((l) => l.className), ["error-text small"]);
  const aside = { invoice_id: "c", set_aside: true, flags: [] };
  const { current, earlier } = splitInvoices([old, live, aside]);
  assert.deepEqual(current.map((i) => i.invoice_id), ["b"]);
  assert.deepEqual(earlier.map((i) => i.invoice_id), ["a", "c"]);
});

test("linked tickets in plain words, named by the other ticket's type", () => {
  assert.equal(linkLabel({ ticket_number: "FT0000167", ticket_type: "finance_tracking", link_type: "exception" }),
    "Finance tracking FT0000167");
  assert.equal(linkLabel({ ticket_number: "RT0002534", ticket_type: "rt" }), "Request RT0002534");
  assert.equal(linkLabel({ ticket_number: "EX0000109", ticket_type: "exception" }), "Exception EX0000109");
  assert.equal(linkLabel({ ticket_number: "PT0000012", ticket_type: "procurement" }), "Procurement ticket PT0000012");
});
