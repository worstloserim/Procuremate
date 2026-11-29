// node --test: Batch P3.2 (three-way match, FT and EX tickets, returns) helpers: the Match table values, the EX
// labels and actions, the requester's plain words, the type filter, the search with FT/EX numbers and pasted links,
// the previous-round Finalise label and the new attention flags.
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  TICKET_TYPES, canCustomerNote, exceptionKindLabel, exceptionPath, exceptionStatusText, invoiceStatusLabel,
  invoiceTone, isPreviousRound, matchStateText, matchValue, matchWaitingText, reasonProblem, ticketQuery,
} from "../src/lib/p2p.js";
import { ATTENTION_LABELS, attentionText } from "../src/lib/home.js";
import { searchProblem, ticketNumber } from "../src/lib/search.js";

const AGENT_ROLES = ["finance_support_agent"];

test("Match table values: money in rupees, GST with %, conditions in words, empty as a dash", () => {
  assert.equal(matchValue({ field: "unit_price", po: "88001" }, "po"), "₹88,001");
  assert.equal(matchValue({ field: "grand_total", invoice: "207682.36" }, "invoice"), "₹2,07,682.36");
  assert.equal(matchValue({ field: "gst_percent", po: "18" }, "po"), "18%");
  assert.equal(matchValue({ field: "condition", received: "wrong_item" }, "received"), "wrong item");
  assert.equal(matchValue({ field: "quantity", received: "1" }, "received"), "1");
  assert.equal(matchValue({ field: "quantity", invoice: null }, "invoice"), "–");
});

test("why the match waits", () => {
  assert.match(matchWaitingText("second_invoice"), /set aside/);
  assert.match(matchWaitingText("invoice_needs_review"), /needs review/);
  assert.match(matchWaitingText("delivery_not_confirmed"), /requester/);
  assert.equal(matchWaitingText(null), "");
});

test("exception labels and the action paths", () => {
  assert.equal(exceptionKindLabel("mismatch"), "Invoice does not match");
  assert.equal(exceptionKindLabel("short"), "Short quantity");
  assert.equal(exceptionKindLabel("return"), "Return and replacement");
  assert.equal(exceptionStatusText({ status: "open" }), "Open");
  assert.equal(exceptionStatusText({ status: "resolved", resolution: "match_passed" }), "Resolved: match passed");
  assert.equal(exceptionStatusText({ status: "resolved", resolution: "agent_resolved" }),
    "Closed by the agent's decision");
  assert.equal(exceptionPath("EX0000001", "close-undelivered"), "/tickets/EX0000001/exception/close-undelivered");
  assert.equal(reasonProblem("  "), "Give a reason.");
  assert.equal(reasonProblem("x".repeat(501)), "At most 500 characters.");
  assert.equal(reasonProblem("credit note received"), null);
});

test("the requester sees plain words only (no amounts, no vendor)", () => {
  assert.equal(matchStateText("matched_closed"), "Delivered and matched; this request is closed.");
  assert.equal(matchStateText("vendor_correcting"), "The vendor is correcting the invoice.");
  assert.equal(matchStateText("return_replace"), "The item will be returned and replaced.");
  assert.equal(matchStateText("short_waiting"), "We have asked the vendor about the missing quantity.");
  assert.equal(matchStateText(null), "");
  for (const state of ["matched_closed", "closed", "vendor_correcting", "short_waiting", "return_replace"]) {
    assert.doesNotMatch(matchStateText(state), /₹|\d/);
  }
});

test("type filter RT / PT / FT / EX, and FT/EX are work notes only", () => {
  assert.deepEqual(TICKET_TYPES.map((o) => o.value), ["", "rt", "procurement", "finance_tracking", "exception",
    "payments_due"]);                                                     // P4.1 adds "Payments due"
  assert.equal(ticketQuery({ type: "exception" }, AGENT_ROLES), "/tickets?type=exception");
  assert.equal(ticketQuery({ type: "exception" }, ["procurement"]), "/tickets");
  assert.equal(canCustomerNote(AGENT_ROLES, { ticket_type: "exception" }), false);
  assert.equal(canCustomerNote(AGENT_ROLES, { ticket_type: "finance_tracking" }), false);
  assert.equal(canCustomerNote(AGENT_ROLES, { ticket_type: "rt" }), true);
});

test("search: FT and EX numbers and a pasted ticket link", () => {
  assert.equal(ticketNumber("ft12"), "FT0000012");
  assert.equal(ticketNumber("EX0000003"), "EX0000003");
  assert.equal(ticketNumber("#/p2p-tickets/RT0002534"), "RT0002534");
  assert.equal(ticketNumber("http://localhost:8080/#/p2p-tickets/ex0000004"), "EX0000004");
  assert.equal(ticketNumber("http://localhost:8080/#/my-requests/RT0002534/"), "RT0002534");
  assert.equal(ticketNumber("#/p2p-tickets"), null);
  assert.equal(searchProblem("#/p2p-tickets/RT0002534"), null);
});

test("invoice statuses superseded and set aside are grey records", () => {
  assert.equal(invoiceStatusLabel("superseded"), "Superseded by a corrected invoice");
  assert.equal(invoiceStatusLabel("set_aside"), "Set aside");
  assert.equal(invoiceTone("superseded"), "");
  assert.equal(invoiceTone("set_aside"), "");
});

test("a ticket back with procurement shows its old Finalise box as the previous round", () => {
  assert.equal(isPreviousRound({ sourcing: { returned: true }, rfq: { status: "closed" } }), true);
  assert.equal(isPreviousRound({ sourcing: { returned: true }, rfq: { status: "open" } }), false);
  assert.equal(isPreviousRound({ sourcing: { returned: false }, rfq: { status: "closed" } }), false);
  assert.equal(isPreviousRound({ rfq: { status: "closed" } }), false);
});

test("new attention flags on Home", () => {
  assert.equal(ATTENTION_LABELS.exception_open, "Exception open: match failed");
  assert.equal(ATTENTION_LABELS.return_pending, "Return to record");
  assert.equal(attentionText(["exception_open", "return_pending"]), "Exception open: match failed · Return to record");
});
