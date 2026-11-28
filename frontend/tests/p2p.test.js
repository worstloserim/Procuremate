// node --test: P2P tickets helpers and chat reply buttons (Batch P1.5).
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  MAX_PDF_MB, MAX_REASON, NOTE_ONLY_HINT, SOURCING_ACTIONS, TICKET_STATUSES, ageText, agentName, approvalAmountText,
  approvalLabel, approvalTone, canAddVendorReply, canCancelSourcing, canConfirmCost, canCustomerNote, canDecide,
  canEditQuote, canReadMail, canReassign, canSource, costText, defaultNoteType, noteHint, quoteCheckLabel,
  quoteCheckTone, quoteFlagText, quoteSourceLabel, quoteStatusLabel, quoteTone, quoteValueText, rejectReasonProblem,
  rfqHeader, rfqReference, rfqStatusLabel, rfqTone, rupees, statusLabel, ticketQuery, ticketTone, vendorFoundProblem,
  vendorReplyProblem, waitProblem, waitsForPo, canFinalise, finaliseProblem, isAssignedAgent, round2Lines,
  selectionLabel, selectionTone, shouldReload, showFewerVendors,
  canRetryPo, penaltyText, poDate, poFileName, poPdfPath, poStateLabel, poTone,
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

// ---------------------------------------------------------------- P1.7: items not in the catalogue
const SOURCING_RT = { source: "non_catalogue", status: "awaiting_procurement", sourcing: { status: "open" } };
const CATALOGUE_RT = { source: "catalogue", status: "awaiting_partner_approval", sourcing: null };

test("the two new statuses have their labels", () => {
  assert.equal(statusLabel("awaiting_procurement"), "Awaiting procurement");
  assert.equal(statusLabel("awaiting_requester_confirmation"), "Awaiting your confirmation");
  assert.ok(TICKET_STATUSES.indexOf("awaiting_procurement") < TICKET_STATUSES.indexOf("awaiting_partner_approval"));
});

test("procurement writes customer notes and sources only on sourcing RTs", () => {
  assert.equal(canCustomerNote(["procurement"], SOURCING_RT), true);
  assert.equal(canCustomerNote(["procurement"], CATALOGUE_RT), false);
  assert.equal(canCustomerNote(["finance_support_agent"], CATALOGUE_RT), true);
  assert.equal(canSource(["procurement"], SOURCING_RT), true);
  assert.equal(canSource(["finance_support_agent"], SOURCING_RT), false);
  assert.equal(canSource(["procurement"], { ...SOURCING_RT, sourcing: { status: "vendor_found" } }), false);
});

test("procurement sees names, never ids (P1.7 manual test fix 1)", () => {
  // procurement has no agent list: the name P2P sent with the ticket is used, else "Finance agent"
  assert.equal(agentName("bb4abb27-0000", [], "Meera Shah"), "Meera Shah");
  assert.equal(agentName("bb4abb27-0000", [], null), "Finance agent");
  assert.equal(agentName("bb4abb27-0000", undefined, undefined), "Finance agent");
  assert.equal(agentName(null, [], "Meera Shah"), "Unassigned");
});

test("staff and requester labels differ only for the requester's confirmation (fix 2)", () => {
  assert.equal(statusLabel("awaiting_requester_confirmation", "staff"), "Awaiting requester confirmation");
  assert.equal(statusLabel("awaiting_requester_confirmation"), "Awaiting your confirmation");
  assert.equal(statusLabel("awaiting_procurement", "staff"), "Awaiting procurement");
  for (const status of TICKET_STATUSES) assert.notEqual(statusLabel(status, "staff"), status);
});

test("sourcing panel: three labelled actions, customer note first, the hint (fix 3)", () => {
  assert.deepEqual(SOURCING_ACTIONS.map((a) => a.label), ["Wait until...", "Not available...", "Vendor found..."]);
  for (const action of SOURCING_ACTIONS) assert.ok(action.help.length > 10 && action.help.length < 80, action.id);
  assert.equal(defaultNoteType(["procurement"], SOURCING_RT), "customer");
  assert.equal(defaultNoteType(["procurement"], { ticket_type: "procurement", source: "catalogue" }), "work");
  assert.equal(defaultNoteType(["finance_support_agent"], SOURCING_RT), "work");
  assert.equal(noteHint(["procurement"], SOURCING_RT), NOTE_ONLY_HINT);
  assert.ok(NOTE_ONLY_HINT.startsWith("A note does not change the ticket."));
  assert.equal(noteHint(["procurement"], CATALOGUE_RT), null);
  assert.equal(noteHint(["procurement"], { ...SOURCING_RT, sourcing: { status: "vendor_found" } }), null);
});

test("vendor found and wait forms", () => {
  const ok = { vendor_code: "V0001", unit_price: "4,500.50", lead_time_days: "10" };
  assert.equal(vendorFoundProblem(ok), null);
  assert.ok(vendorFoundProblem({ ...ok, vendor_code: " " }));
  assert.ok(vendorFoundProblem({ ...ok, unit_price: "0" }));
  assert.ok(vendorFoundProblem({ ...ok, unit_price: "10.123" }));
  assert.ok(vendorFoundProblem({ ...ok, lead_time_days: "2.5" }));
  assert.ok(vendorFoundProblem({ ...ok, lead_time_days: "400" }));
  assert.equal(waitProblem("7"), null);
  assert.ok(waitProblem("0"));
  assert.ok(waitProblem("91"));
});

test("the requester confirms after vendor found and cancels until approval", () => {
  const found = { ...SOURCING_RT, status: "awaiting_requester_confirmation", sourcing: { status: "vendor_found" } };
  assert.equal(canConfirmCost(found), true);
  assert.equal(canConfirmCost(SOURCING_RT), false);
  assert.equal(canCancelSourcing(SOURCING_RT), true);
  assert.equal(canCancelSourcing(found), true);
  assert.equal(canCancelSourcing({ ...found, status: "awaiting_partner_approval" }), false);
  assert.equal(canCancelSourcing(CATALOGUE_RT), false);
  assert.equal(costText({ total: "13500.00", unit_price: "4500.00", lead_time_days: 10 }),
    "₹13,500 (₹4,500 each, GST extra), usual delivery 10 days");
  assert.equal(costText(null), "–");
});

test("ticket list query follows the filters; procurement never sends a type", () => {
  const all = { type: "", status: "", mine: false, includeClosed: false };
  assert.equal(ticketQuery(all, ["finance_support_agent"]), "/tickets");
  assert.equal(ticketQuery({ ...all, type: "rt", status: "pending", mine: true, includeClosed: true },
    ["finance_support_agent"]), "/tickets?type=rt&status=pending&mine=true&include_closed=true");
  assert.equal(ticketQuery({ ...all, type: "rt" }, ["procurement"]), "/tickets");
  assert.equal(ticketQuery({ ...all, sourcing: true }, ["procurement"]), "/tickets?sourcing=true");
});

test("age, agent names and rupees", () => {
  assert.equal(ageText(5.7), "5 h");
  assert.equal(ageText(50), "2 d 2 h");
  assert.equal(ageText(48), "2 d");
  assert.equal(ageText(null), "–");
  const agents = [{ user_id: "a1b2c3d4-0000", full_name: "Meera Shah" }];
  assert.equal(agentName("a1b2c3d4-0000", agents), "Meera Shah");
  assert.equal(agentName(null, agents), "Unassigned");
  assert.equal(agentName("ffffffff-1111", agents), "Finance agent");            // never a raw id (P1.7 fix 1)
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
  for (const role of ["employee", "partner"]) assert.ok(!ids([role]).includes("mailsim"), role);
  // P2.2 (owner decision B3, 27 Nov): procurement opens it to add vendor replies (form only, no inbox)
  assert.ok(ids(["procurement"]).includes("mailsim"));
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

// ---------------------------------------------------------------- RFQ panel (Batch P2.1)
test("RFQ vendor statuses read plainly, with the not-sent reason", () => {
  assert.equal(rfqStatusLabel("sent"), "Asked, waiting");
  assert.equal(rfqStatusLabel("not_sent", "no_quote_email"), "Not sent (no quote email in master data)");
  assert.equal(rfqStatusLabel("replied"), "Quote received");
  assert.equal(rfqTone("sent"), "warn");
  assert.equal(rfqTone("replied"), "ok");
  assert.equal(rfqTone("not_sent"), "bad");
});

test("RFQ header counts vendors and flags fewer than the minimum", () => {
  const rfq = { round: 1, vendors_asked: 2, min_quotes: 3, received: 0, below_minimum: true };
  assert.equal(rfqHeader(rfq), "RFQ round 1 · 2 of 3 vendors asked · 0 quotes received · below minimum");
  assert.equal(rfqHeader({ ...rfq, vendors_asked: 3, received: 1, below_minimum: false }),
    "RFQ round 1 · 3 of 3 vendors asked · 1 quote received");
  assert.equal(rfqHeader(null), "");
});

test("an approved sourcing RT has no RFQ and waits for the PO", () => {
  assert.equal(waitsForPo({ source: "non_catalogue", status: "in_progress", rfq: null }), true);
  assert.equal(waitsForPo({ source: "non_catalogue", status: "awaiting_partner_approval", rfq: null }), false);
  assert.equal(waitsForPo({ source: "catalogue", status: "in_progress", rfq: null }), false);
});

// ---------------------------------------------------------------- vendor quotes (Batch P2.2)
test("who adds vendor replies and who reads the simulator inbox (owner decision B3)", () => {
  assert.ok(canAddVendorReply(["finance_support_agent"]) && canAddVendorReply(["procurement"]));
  for (const role of ["data_admin", "finance_admin", "auditor", "employee", "partner"]) {
    assert.ok(!canAddVendorReply([role]), role);
  }
  assert.ok(canReadMail(["auditor"]) && canReadMail(["finance_support_agent"]));
  assert.ok(!canReadMail(["procurement"]) && !canReadMail(["employee"]));
});

test("the RFQ reference is read from the subject like P2P does", () => {
  assert.equal(rfqReference("RFQ RT0000012 / V0003: 2 each Laptop"), "RT0000012 / V0003");
  assert.equal(rfqReference("re: rfq rt0000012/vt1a2b"), "RT0000012 / VT1A2B");
  assert.equal(rfqReference("Approval needed: RT0000012"), "");
});

test("vendor reply form problems", () => {
  const ok = { reference: "RT0000012 / V0003", from_address: "sales@vendor.example", text: "Price 10" };
  assert.equal(vendorReplyProblem(ok, null), null);
  assert.match(vendorReplyProblem({ ...ok, reference: "hello" }, null), /RFQ reference/);
  assert.match(vendorReplyProblem({ ...ok, from_address: "sales" }, null), /email address/);
  assert.match(vendorReplyProblem({ ...ok, text: " " }, null), /text or attach/);
  assert.equal(vendorReplyProblem({ ...ok, text: "" }, { name: "q.PDF", size: 1000 }), null);
  assert.match(vendorReplyProblem(ok, { name: "q.docx", size: 1000 }), /Only PDF/);
  assert.match(vendorReplyProblem(ok, { name: "q.pdf", size: (MAX_PDF_MB + 1) * 1024 * 1024 }), /at most 5 MB/);
});

test("quote labels, tones, sources, checks and values", () => {
  for (const status of ["reading", "complete", "incomplete", "declined", "needs_review"]) {
    assert.notEqual(quoteStatusLabel(status), status);
  }
  assert.equal(quoteTone("complete"), "ok");
  assert.equal(quoteTone("declined"), "bad");
  assert.equal(quoteTone("needs_review"), "warn");
  assert.equal(quoteSourceLabel("agent"), "Set by agent");
  assert.equal(quoteSourceLabel("default"), "Default");
  assert.equal(quoteCheckLabel("needs_review"), "Check");
  assert.equal(quoteCheckTone("missing"), "bad");
  assert.equal(quoteValueText({ field: "total", value: "188800" }), "₹1,88,800");
  assert.equal(quoteValueText({ field: "gst_percent", value: "18" }), "18%");
  assert.equal(quoteValueText({ field: "delivery_days", value: null }), "–");
  assert.match(quoteFlagText("bank_details_sent"), /clean copy/);
  assert.match(quoteFlagText("instruction_text_found"), /instructions to the bot/);
  assert.ok(canEditQuote({ status: "needs_review" }) && !canEditQuote({ status: "reading" }));
  assert.ok(!canEditQuote({ status: "declined" }) && !canEditQuote(null));
});

test("RFQ header names declined vendors (P2.2)", () => {
  const rfq = { round: 1, vendors_asked: 3, min_quotes: 3, received: 1, declined: 1, below_minimum: false };
  assert.equal(rfqHeader(rfq), "RFQ round 1 · 3 of 3 vendors asked · 1 quote received · 1 declined");
});

// ---------------------------------------------------------------- finalise, stage 7 (Batch P2.3)
test("selection labels and tones", () => {
  for (const s of ["no_usable_quote", "recommended", "on_hold_budget", "awaiting_reapproval", "ready_for_po", "closed"]) {
    assert.notEqual(selectionLabel(s), s);
  }
  assert.equal(selectionTone("ready_for_po"), "ok");
  assert.equal(selectionTone("no_usable_quote"), "bad");
  assert.equal(selectionTone("on_hold_budget"), "warn");
});

test("only the assigned agent finalises, and only while a recommendation waits", () => {
  const t = { assigned_agent_id: "a1", rfq: { selection: { status: "recommended" } } };
  assert.ok(isAssignedAgent(t, "a1") && !isAssignedAgent(t, "a2") && !isAssignedAgent({}, "a1"));
  assert.ok(canFinalise(t, "a1") && !canFinalise(t, "a2"));
  assert.ok(!canFinalise({ ...t, rfq: { selection: { status: "ready_for_po" } } }, "a1"));
});

test("another quote than the recommendation needs a reason", () => {
  assert.equal(finaliseProblem("q1", "q1", ""), null);
  assert.match(finaliseProblem("q2", "q1", " "), /reason/);
  assert.equal(finaliseProblem("q2", "q1", "better warranty"), null);
  assert.match(finaliseProblem("", "q1", ""), /Choose/);
});

test("round 2 lines for the partner", () => {
  const lines = round2Lines({ approved_amount: "160000.00", amount_excl_gst: "176002.00", amount_incl_gst: "207682.36",
    increase_pct: "10.01", vendor_code: "V1", vendor_name: "Acme", quotes_compared: 2,
    followed_recommendation: false, recommended_vendor_code: "V2", reason: "warranty" });
  assert.equal(lines[0], "Second approval: approved before ₹1,60,000 excl. GST.");
  assert.match(lines[1], /₹1,76,002 excl\. GST .*10\.01% above the approved amount\.$/);   // P2.5a wording
  assert.equal(lines[3], "Not the recommended quote (V2). Reason: warranty");
  assert.deepEqual(round2Lines(null), []);
});

// ---------------------------------------------------------------- P2.3a fixes (28 Nov)
test("a recommendation waits for the assigned agent by name", () => {
  assert.equal(selectionLabel("recommended"), "Recommended, waiting for you");
  assert.equal(selectionLabel("recommended", "you"), "Recommended, waiting for you");
  assert.equal(selectionLabel("recommended", "Asha Rao"), "Recommended, waiting for Asha Rao");
  assert.equal(selectionLabel("on_hold_budget", "Asha Rao"), "On hold: budget short");
});

test("the fewer-vendors line goes away once the RFQ or the ticket is closed", () => {
  const rfq = { below_minimum: true, status: "open" };
  assert.ok(showFewerVendors(rfq, { status: "in_progress" }));
  assert.ok(!showFewerVendors({ ...rfq, status: "closed" }, { status: "in_progress" }));
  assert.ok(!showFewerVendors(rfq, { status: "closed" }) && !showFewerVendors(rfq, { status: "cancelled" }));
  assert.ok(!showFewerVendors({ ...rfq, below_minimum: false }, { status: "in_progress" }));
});

test("only 409 and 404 reload the ticket", () => {
  assert.ok(shouldReload({ status: 409 }) && shouldReload({ status: 404 }));
  for (const status of [422, 403, 401, 500, 400]) assert.ok(!shouldReload({ status }), String(status));
  assert.ok(!shouldReload(null));
});

// ---------------------------------------------------------------- Batch P2.4: purchase order panel
test("PO panel labels: raised, on hold, waiting; new selection statuses", () => {
  assert.equal(poStateLabel(null), null);
  assert.equal(poStateLabel({ state: "raised" }), "Raised and emailed to the vendor");
  assert.equal(poStateLabel({ state: "on_hold", hold_label: "Company details are missing" }),
    "On hold: Company details are missing");
  assert.equal(poStateLabel({ state: "waiting" }), "Not raised yet");
  assert.equal(poTone({ state: "raised" }), "ok");
  assert.equal(poTone({ state: "on_hold" }), "warn");
  assert.equal(selectionLabel("po_raised"), "PO raised");
  assert.equal(selectionLabel("po_on_hold"), "Finalised, PO on hold");
  assert.equal(selectionTone("po_raised"), "ok");
});

test("Raise PO again only for the assigned agent while the PO waits", () => {
  const held = { assigned_agent_id: "a1", po: { state: "on_hold", can_retry: true } };
  assert.equal(canRetryPo(held, "a1"), true);
  assert.equal(canRetryPo(held, "a2"), false);
  assert.equal(canRetryPo({ ...held, po: { state: "raised", can_retry: false } }, "a1"), false);
  assert.equal(canRetryPo({ ...held, po: null }, "a1"), false);
});

test("PO dates, penalty line, PDF path and file name", () => {
  assert.equal(poDate("2026-12-05"), "05 Dec 2026");
  assert.equal(poDate(null), "–");
  assert.equal(penaltyText({ pct_per_day: "0.50", max_pct: "10.00", grace_days: 2, source: "default" }),
    "0.5% per day after 2 grace days, at most 10% (company default)");
  assert.equal(penaltyText({ pct_per_day: "1.00", max_pct: "5.00", grace_days: 0, source: "vendor" }),
    "1% per day, at most 5% (vendor terms)");
  assert.equal(poPdfPath("RT0000012"), "/tickets/RT0000012/po/pdf");
  assert.equal(poFileName("PO/2026-27/00001"), "PO-2026-27-00001.pdf");
});

// ---------------------------------------------------------------- Batch P2.5
import {
  SELECTION_STATUSES, canReplyTo, canRequestQuote, canSetDeliveryDate, deliveryDateLabel, deliveryDateProblem,
  deliveryDateTone, poReference, replyReference,
} from "../src/lib/p2p.js";

test("every selection status has a readable label (a raw status never shows, fix 6a)", () => {
  for (const status of SELECTION_STATUSES) {
    const label = selectionLabel(status, "Asha");
    assert.notEqual(label, status);
    assert.notEqual(label.toUpperCase(), label, status);
  }
  for (const status of ["po_on_hold", "po_raised", "superseded", "awaiting_approval", "ready_for_po"]) {
    assert.ok(SELECTION_STATUSES.includes(status), status);
  }
  assert.equal(selectionLabel("po_on_hold", "Asha"), "Finalised, PO on hold");   // the same for every agent
});

test("PO references are read like P2P does, and RFQ references are not PO references", () => {
  assert.equal(poReference("Purchase order PO/2026-27/00001 / RT0000012"), "PO/2026-27/00001 / RT0000012");
  assert.equal(poReference("PO-7 / rt0000012"), "PO-7 / RT0000012");
  assert.equal(poReference("RT0000012 / V0003"), "");
  assert.equal(replyReference("RFQ RT0000012 / V0003: laptop"), "RT0000012 / V0003");
  assert.equal(replyReference("Purchase order PO/2026-27/00001 / RT0000012"), "PO/2026-27/00001 / RT0000012");
  const ok = { reference: "PO/2026-27/00001 / RT0000012", from_address: "sales@vendor.example", text: "5 Dec" };
  assert.equal(vendorReplyProblem(ok, null), null);
  assert.equal(canReplyTo({ direction: "out", kind: "po_sent" }), true);
  assert.equal(canReplyTo({ direction: "out", kind: "rfq" }), true);
  assert.equal(canReplyTo({ direction: "in", kind: "po_reply" }), false);
});

test("the vendor's delivery date on the PO panel", () => {
  const po = { state: "raised", delivery_date_status: "confirmed", vendor_delivery_date: "2026-12-05", date_set_by: "bot" };
  assert.equal(deliveryDateLabel(po), "Confirmed by the vendor: 05 Dec 2026");
  assert.equal(deliveryDateTone(po), "ok");
  assert.equal(deliveryDateLabel({ ...po, delivery_date_status: "later" }),
    "Vendor's date is LATER than Deliver by: 05 Dec 2026");
  assert.equal(deliveryDateLabel({ ...po, delivery_date_status: "later", date_set_by: "u1" }),   // P2.5a answer 2
    "LATER than Deliver by: 05 Dec 2026 (set by the finance agent)");
  assert.equal(deliveryDateTone({ ...po, delivery_date_status: "later" }), "bad");
  assert.equal(deliveryDateLabel({ state: "raised", delivery_date_status: "waiting" }), "Waiting for the vendor's date");
  assert.equal(deliveryDateLabel({ state: "on_hold" }), null);
});

test("Set delivery date: assigned agent only, a date on or after the PO date and a reason", () => {
  const t = { assigned_agent_id: "a1", po: { state: "raised", can_set_date: true } };
  assert.equal(canSetDeliveryDate(t, "a1"), true);
  assert.equal(canSetDeliveryDate(t, "a2"), false);                 // others see the panel, without the form
  assert.match(deliveryDateProblem("", "phone", "2026-11-28"), /Pick the date/);
  assert.match(deliveryDateProblem("2026-11-27", "phone", "2026-11-28"), /on or after the PO date/);
  assert.match(deliveryDateProblem("2026-12-05", " ", "2026-11-28"), /reason/);
  assert.equal(deliveryDateProblem("2026-12-05", "confirmed by phone", "2026-11-28"), null);
});

test("Request the vendor's quote: an approved old-flow sourcing ticket, assigned agent only", () => {
  const t = { assigned_agent_id: "a1", source: "non_catalogue", status: "in_progress", rfq: null };
  assert.equal(canRequestQuote(t, "a1"), true);
  assert.equal(canRequestQuote(t, "a2"), false);
  assert.equal(canRequestQuote({ ...t, rfq: { round: 1 } }, "a1"), false);
  assert.equal(rfqHeader({ round: 2, purpose: "fresh_quotes", vendors_asked: 3, min_quotes: 3, received: 0 }),
    "RFQ round 2 (fresh quotes) · 3 of 3 vendors asked · 0 quotes received");
});

// ---------------------------------------------------------------- Batch P2.5a (fixes from the P2.5 manual test)
import {
  VENDOR_FOUND_BUTTON, VENDOR_FOUND_DONE, changeText, replyFlagLines, requesterCostText, savedReplyRef,
  sourcingSummary,
} from "../src/lib/p2p.js";

test("a) a saved PO reply names the PO reference, an RFQ reply the RFQ one", () => {
  assert.equal(savedReplyRef({ kind: "po_reply", po_number: "PO/2026-27/00004", ticket_number: "RT0002535",
    vendor_code: "V0082" }), "PO/2026-27/00004 / RT0002535");
  assert.equal(savedReplyRef({ kind: "quote", ticket_number: "RT0002535", vendor_code: "V0082" }),
    "RT0002535 / V0082");
});

test("b) 'Confirmed by the vendor' only when the vendor's reply gave the date", () => {
  const po = { state: "raised", delivery_date_status: "confirmed", vendor_delivery_date: "2026-12-05" };
  assert.equal(deliveryDateLabel({ ...po, date_set_by: "bot" }), "Confirmed by the vendor: 05 Dec 2026");
  assert.equal(deliveryDateLabel({ ...po, date_set_by: "8c1f-agent" }),
    "Confirmed: 05 Dec 2026 (set by the finance agent)");
});

test("c) reply flags: red until reviewed, then grey with 'Reviewed:'", () => {
  const open = replyFlagLines({ flags: ["instruction_text_found"], reviewed: false });
  assert.equal(open[0].className, "error-text small");
  assert.match(open[0].text, /^The reply has text that looks like instructions/);
  const done = replyFlagLines({ flags: ["instruction_text_found"], reviewed: true });
  assert.equal(done[0].className, "muted small");
  assert.match(done[0].text, /^Reviewed: The reply has text that looks like instructions/);
  assert.deepEqual(replyFlagLines(null), []);
});

test("d) the change against the approved amount in words, never a minus sign", () => {
  assert.equal(changeText("-1.25"), "1.25% below the approved amount");
  assert.equal(changeText("10.01"), "10.01% above the approved amount");
  assert.equal(changeText("-6.25"), "6.25% below the approved amount");
  assert.equal(changeText("0.00"), "same as the approved amount");
  assert.equal(changeText(null), "");
  const lines = round2Lines({ approved_amount: "1", amount_excl_gst: "1", amount_incl_gst: "1", increase_pct: "12.5",
    vendor_code: "V1", vendor_name: "A", quotes_compared: 1, followed_recommendation: true });
  assert.match(lines[1], /12\.50% above the approved amount\.$/);
  assert.ok(!lines.join(" ").includes("% more"));
});

test("e) Vendor found asks the vendor for a quote; the requester is not mentioned", () => {
  const found = SOURCING_ACTIONS.find((a) => a.id === "vendor-found");
  assert.equal(found.help, "Asks the vendor for a formal quote (RFQ).");
  assert.equal(VENDOR_FOUND_BUTTON, "Ask the vendor for a quote");
  for (const text of [found.help, VENDOR_FOUND_BUTTON, VENDOR_FOUND_DONE]) assert.ok(!/requester/i.test(text), text);
});

test("f) back to procurement: no old price; staff see the previous vendor", () => {
  const back = { status: "open", unit_price: null, total: null, lead_time_days: null, returned: true,
    previous_vendor_code: "V0082", previous_vendor_name: "Acme Traders", previous_outcome: "declined" };
  assert.equal(sourcingSummary(back), "open · previous vendor V0082 Acme Traders declined");
  assert.equal(sourcingSummary({ ...back, previous_outcome: "no_quote" }),
    "open · previous vendor V0082 Acme Traders sent no quote");
  assert.ok(!sourcingSummary(back).includes("₹"));
  assert.equal(requesterCostText({ source: "non_catalogue", sourcing: back }), "procurement is finding a vendor");
  // a current vendor and cost still show
  const found = { status: "vendor_found", vendor_code: "V0082", vendor_name: "Acme Traders", unit_price: "2000.00",
    total: "2000.00", lead_time_days: 5 };
  assert.match(sourcingSummary(found), /^vendor_found · V0082 Acme Traders · ₹2,000 /);
  assert.match(requesterCostText({ sourcing: found }), /^cost ₹2,000 /);
});

test("f) a new sourcing ticket that never had a vendor: no previous vendor, no price", () => {
  const fresh = { status: "open", unit_price: null, total: null, lead_time_days: null, returned: false };
  assert.equal(sourcingSummary(fresh), "open");
  assert.equal(requesterCostText({ source: "non_catalogue", sourcing: fresh }), "procurement is finding a vendor");
});
