// node --test: Batch P3.1 (delivery and invoice) helpers: the Delivery and invoice panel, the delivery answer, the
// Mail simulator reply type, the Home card and the new attention flags.
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  DELIVERY_OUTCOMES, REPLY_KINDS, canConfirmDelivery, canEditInvoice, canMarkReviewed, canRecordDelivery,
  confirmationText, deliveryAnswerBody, deliveryAnswerProblem, invoiceChecksOk, invoiceFileName, invoiceFlagLines,
  invoiceLineCheck, invoicePdfPath, invoiceStatusLabel, invoiceTone, isUnmatched, mailFlagText, noteAuthor,
  outcomeLabel, quoteFlagText,
  quoteSourceLabel, savedReplyPlace, savedReplyRef, todayIst, vendorReplyProblem,
} from "../src/lib/p2p.js";
import { ATTENTION_LABELS, attentionText, deliveryWaiting } from "../src/lib/home.js";

const AGENT = "11111111-1111-1111-1111-111111111111";
const ticket = (extra = {}) => ({ ticket_number: "RT0000012", status: "pending", assigned_agent_id: AGENT,
  delivery: { can_record: true, awaiting_confirmation: true }, ...extra });

test("invoice status labels, tones and flags (red until reviewed; bank details always grey)", () => {
  assert.equal(invoiceStatusLabel("needs_review"), "Needs review");
  assert.equal(invoiceStatusLabel("complete"), "Complete");
  assert.equal(invoiceTone("complete"), "ok");
  assert.equal(invoiceTone("needs_review"), "bad");
  const inv = { flags: ["bank_change_requested"], flag_text: { bank_change_requested: "the vendor asks to change" },
    has_bank_details: true, reviewed: false };
  const red = invoiceFlagLines(inv);
  assert.equal(red[0].className, "error-text small");
  assert.equal(red[0].text, "The vendor asks to change");
  assert.equal(red[1].flag, "bank_details_sent");
  assert.equal(red[1].className, "muted small");
  const grey = invoiceFlagLines({ ...inv, reviewed: true });
  assert.ok(grey[0].text.startsWith("Reviewed: "));
  assert.equal(grey[0].className, "muted small");
  assert.deepEqual(invoiceFlagLines(null), []);
});

test("Mark reviewed needs every check ok; only the assigned agent edits and records", () => {
  const ok = { status: "needs_review", flags: ["instruction_text_found"], reviewed: false,
    fields: [{ field: "invoice_number", check: "ok" }],
    lines: [{ line_no: 1, checks: { quantity: { check: "ok" } } }] };
  assert.equal(invoiceChecksOk(ok), true);
  assert.equal(invoiceChecksOk({ ...ok, fields: [{ field: "grand_total", check: "needs_review" }] }), false);
  assert.equal(invoiceChecksOk({ ...ok, lines: [] }), false);
  assert.equal(canMarkReviewed(ok), true);
  assert.equal(canMarkReviewed({ ...ok, reviewed: true }), false);
  assert.equal(canMarkReviewed({ ...ok, status: "complete", flags: [] }), false);
  assert.equal(canEditInvoice(ticket(), AGENT), true);
  assert.equal(canEditInvoice(ticket(), "someone-else"), false);
  assert.equal(canEditInvoice(ticket({ status: "closed" }), AGENT), false);
  assert.equal(canRecordDelivery(ticket(), AGENT), true);
  assert.equal(canRecordDelivery(ticket({ delivery: { can_record: false } }), AGENT), false);
  assert.equal(invoiceLineCheck({ quantity: null }, "quantity").check, "missing");
  assert.equal(quoteSourceLabel("po"), "From the PO terms");
});

test("invoice download path and our own file name", () => {
  assert.equal(invoicePdfPath("RT0000012", "abc/def"), "/tickets/RT0000012/invoices/abc%2Fdef/pdf");
  assert.equal(invoiceFileName("RT0000012", "1234567890ab"), "RT0000012-invoice-12345678.pdf");
});

test("the delivery answer: description for problems, quantity for short, no future date", () => {
  const opts = { ordered: "2", today: "2026-11-28" };
  assert.deepEqual(DELIVERY_OUTCOMES.map((o) => o.value), ["received_ok", "damaged", "wrong_item", "short_quantity"]);
  assert.equal(deliveryAnswerProblem({ outcome: "" }, opts), "Choose what happened.");
  assert.equal(deliveryAnswerProblem({ outcome: "received_ok", received_date: "2026-11-28" }, opts), null);
  assert.match(deliveryAnswerProblem({ outcome: "received_ok", received_date: "2026-11-29" }, opts), /future/);
  assert.match(deliveryAnswerProblem({ outcome: "damaged", description: " " }, opts), /Describe/);
  assert.equal(deliveryAnswerProblem({ outcome: "wrong_item", description: "blue, not black" }, opts), null);
  assert.match(deliveryAnswerProblem({ outcome: "short_quantity", description: "x", quantity_received: "" }, opts),
    /quantity you received/);
  assert.match(deliveryAnswerProblem({ outcome: "short_quantity", description: "x", quantity_received: "2" }, opts),
    /less than the 2 ordered/);
  assert.equal(deliveryAnswerProblem({ outcome: "short_quantity", description: "x", quantity_received: "0" }, opts),
    null);
  assert.match(deliveryAnswerProblem({ outcome: "received_ok" }, { ...opts, needsReason: true }), /reason/);
  assert.deepEqual(deliveryAnswerBody({ outcome: "received_ok", received_date: "", description: "  " }),
    { outcome: "received_ok" });
  assert.deepEqual(deliveryAnswerBody({ outcome: "short_quantity", quantity_received: 1, description: " one box ",
    reason: " phone " }, { withReason: true }),
  { outcome: "short_quantity", quantity_received: "1", description: "one box", reason: "phone" });
  assert.equal(canConfirmDelivery({ delivery: { awaiting_confirmation: true } }), true);
  assert.equal(canConfirmDelivery({ delivery: null }), false);
  assert.equal(outcomeLabel("short_quantity"), "Short quantity");
});

test("confirmation text says who recorded it", () => {
  assert.equal(confirmationText({ outcome: "received_ok", received_date: "2026-11-28", recorded_by_type: "requester",
    lines: [] }), "Received and fine · received on 28 Nov 2026 · answered by the requester");
  assert.equal(confirmationText({ outcome: "short_quantity", received_date: "2026-11-28", recorded_by_type: "agent",
    recorded_by_name: "Asha", on_behalf_of_name: "Ravi", reason: "confirmed by phone",
    lines: [{ condition: "short", quantity_received: "1", quantity_ordered: "2" }] }),
  "Short quantity · received on 28 Nov 2026 · 1 of 2 · recorded by Asha on behalf of Ravi (confirmed by phone)");
  assert.equal(confirmationText(null), null);
});

test("today in India for the received-date default", () => {
  assert.equal(todayIst(new Date("2026-11-28T19:00:00Z")), "2026-11-29");   // 00:30 IST next day
  assert.equal(todayIst(new Date("2026-11-28T10:00:00Z")), "2026-11-28");
});

test("Mail simulator: the delivery_invoice reply type sends any reference; unmatched emails are marked", () => {
  assert.ok(REPLY_KINDS.some((k) => k.value === "delivery_invoice"));
  const form = { reference: "our invoice", from_address: "a@vendor.example", text: "Delivered", kind: "delivery_invoice" };
  assert.equal(vendorReplyProblem(form, null), null);
  assert.match(vendorReplyProblem({ ...form, reference: " " }, null), /PO reference/);
  assert.match(vendorReplyProblem({ ...form, kind: "" }, null), /RFQ reference/);        // the old rule stays
  assert.equal(savedReplyRef({ kind: "delivery_invoice", po_number: "PO/2026-27/00001", ticket_number: "RT0000012" }),
    "PO/2026-27/00001 / RT0000012");
  assert.equal(savedReplyRef({ kind: "delivery_invoice", po_number: null, ticket_number: null }), "an unknown reference");
  assert.equal(savedReplyPlace({ kind: "delivery_invoice", po_number: "PO/1" }), "Delivery and invoice");
  assert.equal(savedReplyPlace({ kind: "po_reply" }), "Purchase order");
  assert.equal(isUnmatched({ flags: ["unknown_reference"] }), true);
  assert.equal(isUnmatched({ flags: ["bank_details_sent"] }), false);
  for (const flag of ["unknown_po_reference", "unknown_reference", "duplicate_invoice", "second_invoice",
    "bank_change_requested", "vendor_gstin_not_on_record", "ticket_closed"]) {
    assert.notEqual(quoteFlagText(flag), flag);
  }
});

test("Home: the Please confirm delivery card and the new attention flags", () => {
  const rows = [{ ticket_number: "RT1", status: "pending", delivery: { awaiting_confirmation: true } },
    { ticket_number: "RT2", status: "pending", delivery: { awaiting_confirmation: false } },
    { ticket_number: "RT3", status: "closed", delivery: { awaiting_confirmation: true } },
    { ticket_number: "RT4", status: "in_progress", delivery: null }];
  assert.deepEqual(deliveryWaiting(rows).map((t) => t.ticket_number), ["RT1"]);
  assert.equal(ATTENTION_LABELS.invoice_needs_review, "Invoice needs review");
  assert.equal(attentionText(["invoice_needs_review", "delivery_unconfirmed"]),
    "Invoice needs review · Delivery not confirmed by the requester");
});

test("fix 1: the bank-details line mentions the PDF only when a PDF came; invoices keep the PDF", () => {
  const noPdf = mailFlagText("bank_details_sent", { kind: "delivery_invoice", attachments: [] });
  assert.equal(noPdf, "Contains bank details: removed from the email text.");
  assert.doesNotMatch(noPdf, /PDF|clean copy/);
  assert.match(mailFlagText("bank_details_sent", { kind: "delivery_invoice", has_pdf: true }), /PDF is kept/);
  assert.doesNotMatch(mailFlagText("bank_details_sent", { kind: "vendor_reply", attachments: [] }), /PDF/);
  assert.match(mailFlagText("bank_details_sent", { kind: "vendor_reply", attachments: [{}] }), /PDF not stored/);  // A2
  assert.match(mailFlagText("bank_details_sent", { kind: "po_reply" }), /clean copy/);   // unknown: old text
  assert.equal(mailFlagText("unknown_reference", {}), quoteFlagText("unknown_reference"));
});

test("fix 2: no GSTIN on record is a grey info line", () => {
  const lines = invoiceFlagLines({ flags: [], info_flags: ["vendor_gstin_not_on_record"],
    flag_text: { vendor_gstin_not_on_record: "the vendor has no GSTIN in master data" }, reviewed: false });
  assert.deepEqual(lines, [{ flag: "vendor_gstin_not_on_record", text: "The vendor has no GSTIN in master data",
    className: "muted small" }]);
});

test("fix 3: the requester's own notes show Requester, not Agent", () => {
  const t = { requester_id: "r-1" };
  assert.equal(noteAuthor({ author_type: "person", author_id: "r-1" }, t), "Requester");
  assert.equal(noteAuthor({ author_type: "person", author_id: "a-1" }, t), "Agent");
  assert.equal(noteAuthor({ author_type: "bot", author_id: "bot" }, t), "Bot");
});

test("new user-facing texts never name the product", () => {
  const texts = [...REPLY_KINDS.map((k) => k.label), ...DELIVERY_OUTCOMES.map((o) => o.label),
    ...Object.values(ATTENTION_LABELS), quoteFlagText("unknown_reference"), quoteFlagText("duplicate_invoice")];
  for (const text of texts) assert.doesNotMatch(text, /FinanceFlow|ProcureMate/);
});
