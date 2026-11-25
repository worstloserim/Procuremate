// node --test: P2P tickets helpers and chat reply buttons (Batch P1.5).
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  MAX_REASON, TICKET_STATUSES, ageText, agentName, approvalAmountText, approvalLabel, approvalTone, canCustomerNote,
  canDecide, canReassign, rejectReasonProblem, rupees, statusLabel, ticketQuery, ticketTone,
} from "../src/lib/p2p.js";
import { actionsFor, messageToItem } from "../src/lib/format.js";
import { screensFor } from "../src/lib/roles.js";

test("every ticket status has a readable label and a colour", () => {
  for (const status of TICKET_STATUSES) {
    assert.notEqual(statusLabel(status), status);
    assert.ok(["ok", "bad", "info", "warn"].includes(ticketTone(status)));
  }
  assert.equal(statusLabel("awaiting_partner_approval"), "Awaiting partner approval");
  assert.equal(ticketTone("closed"), "ok");
  assert.equal(ticketTone("cancelled"), "bad");
});

test("only finance agents reassign and write customer notes; procurement writes work notes only", () => {
  assert.equal(canReassign(["finance_support_agent"]), true);
  assert.equal(canCustomerNote(["finance_support_agent"]), true);
  assert.equal(canReassign(["procurement"]), false);
  assert.equal(canCustomerNote(["procurement"]), false);
});

test("My requests is for everyone; P2P tickets for finance agents and procurement only", () => {
  const ids = (roles) => screensFor(roles).map((s) => s.id);
  assert.ok(ids(["employee"]).includes("myrequests"));
  assert.ok(!ids(["employee"]).includes("p2ptickets"));
  assert.ok(!ids(["employee", "partner"]).includes("p2ptickets"));
  assert.ok(ids(["finance_support_agent"]).includes("p2ptickets"));
  assert.ok(ids(["procurement"]).includes("p2ptickets"));
});

test("ticket list query follows the filters; procurement never sends a type", () => {
  const all = { type: "", status: "", mine: false, includeClosed: false };
  assert.equal(ticketQuery(all, ["finance_support_agent"]), "/tickets");
  assert.equal(ticketQuery({ ...all, type: "rt", status: "pending", mine: true, includeClosed: true },
    ["finance_support_agent"]), "/tickets?type=rt&status=pending&mine=true&include_closed=true");
  assert.equal(ticketQuery({ ...all, type: "rt" }, ["procurement"]), "/tickets");
});

test("age, agent names and rupees", () => {
  assert.equal(ageText(5.7), "5 h");
  assert.equal(ageText(50), "2 d 2 h");
  assert.equal(ageText(48), "2 d");
  assert.equal(ageText(null), "–");
  const agents = [{ user_id: "a1b2c3d4-0000", full_name: "Meera Shah" }];
  assert.equal(agentName("a1b2c3d4-0000", agents), "Meera Shah");
  assert.equal(agentName(null, agents), "Unassigned");
  assert.equal(agentName("ffffffff-1111", agents), "ffffffff…");
  assert.equal(rupees("160000.00"), "₹1,60,000");
  assert.equal(rupees(null), "–");
});

test("Approvals tab is for partners only; the Mail simulator for admins (P1.6)", () => {
  const ids = (roles) => screensFor(roles).map((s) => s.id);
  assert.ok(ids(["employee", "partner"]).includes("approvals"));
  assert.ok(!ids(["employee"]).includes("approvals"));
  assert.ok(!ids(["finance_support_agent"]).includes("approvals"));
  for (const role of ["finance_support_agent", "data_admin", "finance_admin", "auditor"]) {
    assert.ok(ids([role]).includes("mailsim"), role);
  }
  for (const role of ["employee", "partner", "procurement"]) assert.ok(!ids([role]).includes("mailsim"), role);
});

test("approval labels, tones and who can decide", () => {
  for (const status of ["pending", "approved", "rejected", "expired"]) {
    assert.notEqual(approvalLabel(status), status);
    assert.ok(["ok", "bad", "warn"].includes(approvalTone(status)));
  }
  assert.equal(approvalTone("approved"), "ok");
  assert.equal(approvalTone("expired"), "bad");
  assert.equal(canDecide({ approval_status: "pending" }), true);
  assert.equal(canDecide({ approval_status: "approved" }), false);
  assert.equal(canDecide(null), false);
});

test("a rejection needs a reason of at most 500 characters", () => {
  assert.ok(rejectReasonProblem(""));
  assert.ok(rejectReasonProblem("   "));
  assert.ok(rejectReasonProblem(undefined));
  assert.equal(rejectReasonProblem("Budget is for Q4"), null);
  assert.equal(MAX_REASON, 500);
  assert.ok(rejectReasonProblem("x".repeat(501)));
  assert.equal(rejectReasonProblem("x".repeat(500)), null);
});

test("approval amount text", () => {
  assert.equal(approvalAmountText({ amount: "160000.00", amount_basis: "estimate" }), "Estimated cost ₹1,60,000 (GST extra)");
  assert.equal(approvalAmountText({ amount: "90000.00", amount_basis: "final_quote" }), "Final quoted cost ₹90,000 (GST extra)");
});

test("a reloaded chat in API order (question, then answer) shows the date buttons on the last answer", () => {
  const keep = { label: "Keep 2026-11-27", reply: "Keep the date 2026-11-27" };
  const later = { label: "Choose a later date", reply: "I will choose a later date" };
  const items = [
    { message_id: "u1", role: "user", content: "I need 2 laptops by next Friday" },
    { message_id: "a1", role: "assistant", content: "Usual delivery takes 5 to 7 days…", status: "ANSWERED",
      actions: [keep, later] },
  ].map(messageToItem);
  assert.deepEqual(actionsFor(items, 1), [keep, later]);
  // the old bug: the same timestamp put the question after the answer, which hid the buttons
  assert.deepEqual(actionsFor([items[1], items[0]], 0), []);
});

test("stored answers keep their reply buttons; only the newest answer shows them", () => {
  const yes = { label: "Yes, send for approval", reply: "Yes, send the approval request" };
  const items = [
    { message_id: "1", role: "assistant", content: "Estimated…", status: "ANSWERED", actions: [{ label: "x", reply: "x" }] },
    { message_id: "2", role: "user", content: "PRJ-101 T01" },
    { message_id: "3", role: "assistant", content: "Shall I send…?", status: "ANSWERED", actions: [yes] },
  ].map(messageToItem);
  assert.deepEqual(items[2].actions, [yes]);
  assert.deepEqual(actionsFor(items, 0), []);           // an older step is closed
  assert.deepEqual(actionsFor(items, 2), [yes]);
  assert.deepEqual(actionsFor(items, 1), []);           // a user message has none
  assert.deepEqual(messageToItem({ message_id: "4", role: "assistant", content: "Hi" }).actions, []);
});
