// P2P tickets: small helpers for the My requests and P2P tickets pages (Batch P1.5).
// Kept free of React so they can be tested with node --test.
import { moneyValue, parseMoney } from "./money.js";

export const TICKET_STATUSES = [
  "new", "awaiting_procurement", "awaiting_requester_confirmation", "awaiting_partner_approval",
  "awaiting_vendor_details", "in_progress", "pending", "closed", "cancelled",
];

const STATUS_LABELS = {
  new: "New",
  awaiting_procurement: "Awaiting procurement",                  // P1.7 (owner decision Q2, 26 Nov)
  awaiting_requester_confirmation: "Awaiting your confirmation",
  awaiting_partner_approval: "Awaiting partner approval",
  awaiting_vendor_details: "Awaiting vendor details",
  in_progress: "In progress",
  pending: "Pending",
  closed: "Closed",
  cancelled: "Cancelled",
};

// Staff pages (P2P tickets) speak about the requester, not to them (P1.7 manual test fix 2).
const STAFF_LABELS = { awaiting_requester_confirmation: "Awaiting requester confirmation" };

/** "awaiting_partner_approval" -> "Awaiting partner approval". audience "staff" for the P2P tickets page;
 *  the requester's own pages use the default ("Awaiting your confirmation"). */
export function statusLabel(status, audience = "requester") {
  if (audience === "staff" && STAFF_LABELS[status]) return STAFF_LABELS[status];
  return STATUS_LABELS[status] ?? status;
}

/** Colour of a ticket status pill (classes in styles.css). */
export function ticketTone(status) {
  if (status === "closed") return "ok";
  if (status === "cancelled") return "bad";
  if (status === "in_progress") return "info";
  return "warn";
}

/** Ticket age for the queue: 5 -> "5 h", 50 -> "2 d 2 h". */
export function ageText(hours) {
  if (hours == null) return "–";
  const h = Math.max(0, Math.floor(hours));
  if (h < 24) return `${h} h`;
  const days = Math.floor(h / 24);
  return h % 24 ? `${days} d ${h % 24} h` : `${days} d`;
}

const AGENT = "finance_support_agent";
const PROCUREMENT = "procurement";
const INTERNAL_TYPES = ["finance_tracking", "exception"];

/** P3.2: the type filter of P2P tickets (finance agents). */
export const TICKET_TYPES = [
  { value: "", label: "All types" },
  { value: "rt", label: "RT (requests)" },
  { value: "procurement", label: "PT (procurement)" },
  { value: "finance_tracking", label: "FT (finance tracking)" },
  { value: "exception", label: "EX (exceptions)" },
  { value: "payments_due", label: "Payments due" },       // P4.1: open FTs ready for payment, soonest due first
];

/** P4.1: the type filter's "Payments due" choice. */
export const PAYMENTS_DUE = "payments_due";

/** Only finance agents reassign tickets. */
export function canReassign(roles) {
  return roles.includes(AGENT);
}

/** Customer notes: finance agents on every ticket; procurement only on the RTs it sources (P1.7). */
export function canCustomerNote(roles, ticket) {
  if (INTERNAL_TYPES.includes(ticket?.ticket_type)) return false;   // P3.2: FT and EX are internal
  if (roles.includes(AGENT)) return true;
  return roles.includes(PROCUREMENT) && ticket?.source === "non_catalogue";
}

/** The sourcing panel (Wait, Not available, Vendor found): procurement, on an open sourcing RT. */
export function canSource(roles, ticket) {
  return roles.includes(PROCUREMENT) && ticket?.source === "non_catalogue" && ticket?.sourcing?.status === "open";
}

/** Query string for GET /tickets from the page's filters. Procurement never sends a type (P2P limits it). */
export function ticketQuery(filters, roles) {
  const params = new URLSearchParams();
  if (filters.type === PAYMENTS_DUE && canReassign(roles)) params.set("payments_due", "true");
  else if (filters.type && canReassign(roles)) params.set("type", filters.type);
  if (filters.status) params.set("status", filters.status);
  if (filters.mine) params.set("mine", "true");
  if (filters.includeClosed) params.set("include_closed", "true");
  if (filters.sourcing) params.set("sourcing", "true");
  const text = params.toString();
  return text ? `/tickets?${text}` : "/tickets";
}

/** Who a ticket is assigned to: the agent list (finance agents), else the name P2P sent with the ticket,
 *  else "Finance agent" (Identity was down). Never a raw id (P1.7 manual test fix 1). */
export function agentName(agentId, agents, name) {
  if (!agentId) return "Unassigned";
  const agent = (agents || []).find((a) => a.user_id === agentId);
  return agent?.full_name || name || "Finance agent";
}

/** Money from P2P ("160000.00") in Indian format, or "–". */
export function rupees(value) {
  if (value == null || value === "") return "–";
  return `₹${Number(value).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
}

// ---------------------------------------------------------------- items not in the catalogue (Batch P1.7)
/** The three sourcing actions, in the order shown at the top of the panel (P1.7 manual test fix 3). */
export const SOURCING_ACTIONS = [
  { id: "wait", label: "Wait until...", help: "Pauses the daily reminders for some days." },
  { id: "not-available", label: "Not available...", help: "Closes the ticket; the requester gets your reason." },
  // P2.5 option A: Vendor found sends an RFQ to that vendor (P2.5a wording fix)
  { id: "vendor-found", label: "Vendor found...", help: "Asks the vendor for a formal quote (RFQ)." },
];
export const VENDOR_FOUND_BUTTON = "Ask the vendor for a quote";
export const VENDOR_FOUND_DONE = "The vendor is asked for a formal quote (RFQ).";

export const NOTE_ONLY_HINT = "A note does not change the ticket. To pause reminders, close it or add the vendor, "
  + "use the actions above.";

/** Procurement on a sourcing ticket writes updates for the requester, so the note type starts at Customer note. */
export function defaultNoteType(roles, ticket) {
  return roles.includes(PROCUREMENT) && ticket?.source === "non_catalogue" ? "customer" : "work";
}

/** The hint under the note box: only where the sourcing actions exist. */
export function noteHint(roles, ticket) {
  return canSource(roles, ticket) ? NOTE_ONLY_HINT : null;
}

/** Problem with the Vendor found form, or null. P2P checks the same rules again. */
export function vendorFoundProblem(form) {
  if (!(form.vendor_code ?? "").trim()) return "Choose the vendor (add it in Data admin > Vendors first).";
  const price = Number(String(form.unit_price ?? "").replace(/,/g, ""));
  if (!(price > 0)) return "Unit price must be more than 0 (GST excluded).";
  if (!/^\d+(\.\d{1,2})?$/.test(String(form.unit_price ?? "").replace(/,/g, "").trim())) return "At most 2 decimals.";
  const lead = Number(form.lead_time_days);
  if (!Number.isInteger(lead) || lead < 0 || lead > 365) return "Lead time must be 0 to 365 days.";
  return null;
}

/** Problem with a wait, or null: 1 to 90 days. */
export function waitProblem(days) {
  const n = Number(days);
  return Number.isInteger(n) && n >= 1 && n <= 90 ? null : "Wait 1 to 90 days.";
}

/** The requester can confirm the cost only after "Vendor found". */
export function canConfirmCost(ticket) {
  return ticket?.status === "awaiting_requester_confirmation" && ticket?.sourcing?.status === "vendor_found";
}

/** The requester can cancel a sourcing request until it goes for approval. */
export function canCancelSourcing(ticket) {
  return ticket?.source === "non_catalogue"
    && ["awaiting_procurement", "awaiting_requester_confirmation"].includes(ticket?.status);
}

/** "₹13,500 (₹4,500 each, GST extra), usual delivery 10 days" */
export function costText(sourcing) {
  if (!sourcing?.total) return "–";
  return `${rupees(sourcing.total)} (${rupees(sourcing.unit_price)} each, GST extra), usual delivery `
    + `${sourcing.lead_time_days} days`;
}

/** P2.5a: the requester's cost words on a sourcing request. No price until a vendor's cost is there (also after
 *  the vendor declined: P2P then sends no price). */
export function requesterCostText(ticket) {
  return ticket?.sourcing?.total ? `cost ${costText(ticket.sourcing)}` : "procurement is finding a vendor";
}

const PREVIOUS_OUTCOME = { declined: "declined", no_quote: "sent no quote" };

/** P2.5a: the staff Sourcing line. "open · previous vendor V0082 Acme Traders declined"; the current vendor and
 *  cost only while they are current. */
export function sourcingSummary(sourcing, when = (v) => v) {
  if (!sourcing) return "–";
  const parts = [sourcing.status];
  if (sourcing.wait_until) parts.push(`wait until ${when(sourcing.wait_until)}`);
  if (sourcing.previous_vendor_code) {
    parts.push(`previous vendor ${sourcing.previous_vendor_code} ${sourcing.previous_vendor_name} `
      + (PREVIOUS_OUTCOME[sourcing.previous_outcome] ?? "sent no quote"));
  }
  if (sourcing.vendor_code) parts.push(`${sourcing.vendor_code} ${sourcing.vendor_name}`);
  if (sourcing.total) parts.push(costText(sourcing));
  if (sourcing.reason) parts.push(sourcing.reason);
  return parts.join(" · ");
}

// ---------------------------------------------------------------- RFQ panel (Batch P2.1)
const RFQ_LABELS = {
  sent: "Asked, waiting",
  replied: "Quote received",
  no_reply: "No reply",
  declined: "Declined",
  not_sent: "Not sent",
};
const RFQ_REASONS = { no_quote_email: "no quote email in master data" };

/** "not_sent" + "no_quote_email" -> "Not sent (no quote email in master data)". */
export function rfqStatusLabel(status, reason) {
  const label = RFQ_LABELS[status] ?? status;
  return reason ? `${label} (${RFQ_REASONS[reason] ?? reason})` : label;
}

export function rfqTone(status) {
  if (status === "replied") return "ok";
  if (status === "not_sent" || status === "no_reply" || status === "declined") return "bad";
  return "warn";
}

/** "RFQ round 1 · 2 of 3 vendors asked · 0 quotes received · 1 declined · below minimum" */
export function rfqHeader(rfq) {
  if (!rfq) return "";
  // P2.5: fresh quotes (the chosen quote expired) and the one vendor procurement found are named
  const purpose = { fresh_quotes: " (fresh quotes)", sourcing: " (vendor found by procurement)" }[rfq.purpose] ?? "";
  const parts = [`RFQ round ${rfq.round}${purpose}`, `${rfq.vendors_asked} of ${rfq.min_quotes} vendors asked`,
    `${rfq.received} quote${rfq.received === 1 ? "" : "s"} received`];
  if (rfq.declined) parts.push(`${rfq.declined} declined`);
  if (rfq.below_minimum) parts.push("below minimum");
  return parts.join(" · ");
}

// ---------------------------------------------------------------- vendor quotes (Batch P2.2)
const QUOTE_LABELS = {
  reading: "Being read",
  complete: "Complete",
  incomplete: "Incomplete",
  declined: "Declined",
  needs_review: "Needs review",
};

export function quoteStatusLabel(status) {
  return QUOTE_LABELS[status] ?? status;
}

export function quoteTone(status) {
  if (status === "complete") return "ok";
  if (status === "declined") return "bad";
  if (status === "reading") return "info";
  return "warn";
}

const SOURCE_LABELS = { model: "Read by bot", agent: "Set by agent", default: "Default",
  po: "From the PO terms" };   // P3.1: invoice payment days

/** Where a quote value came from (model | agent | default). */
export function quoteSourceLabel(source) {
  return SOURCE_LABELS[source] ?? source;
}

const CHECK_LABELS = { ok: "OK", needs_review: "Check", missing: "Missing" };

export function quoteCheckLabel(check) {
  return CHECK_LABELS[check] ?? check;
}

export function quoteCheckTone(check) {
  if (check === "ok") return "ok";
  if (check === "missing") return "bad";
  return "warn";
}

const MONEY_FIELDS = ["unit_price", "total"];

/** A quote value for the table: money as ₹1,88,800, GST as 18%, empty as "–". */
export function quoteValueText(field) {
  if (field?.value == null || field.value === "") return "–";
  if (MONEY_FIELDS.includes(field.field)) return rupees(field.value);
  if (field.field === "gst_percent") return `${field.value}%`;
  return String(field.value);
}

// Same words as P2P's work note (app/supervisor/quotes.py FLAG_TEXT), short for the panel.
const FLAG_TEXT = {
  bank_details_sent: "Vendor sent bank details: removed, PDF not stored. Ask the vendor for a clean copy.",
  instruction_text_found: "The reply has text that looks like instructions to the bot. Read it yourself and fill "
    + "the fields.",
  blocked_text: "The reply has text the input guard does not allow. Read it yourself.",
  text_cut: "The reply was too long; only the first part was read.",
  no_text: "The reply has no text to read.",
  pdf_encrypted: "The PDF is password protected.",
  pdf_too_many_pages: "The PDF has too many pages to read.",
  pdf_unreadable: "The PDF could not be read.",
  pdf_no_text: "The PDF has no text (a scan?). No OCR yet: read it yourself.",
  read_failed: "The model could not be reached. Fill the fields yourself.",
  unreadable_answer: "The model's answer could not be read. Fill the fields yourself.",
  rfq_closed: "The RFQ was closed before the reply was read.",
  // P3.1: delivery and invoice emails
  unknown_po_reference: "The reference does not match this ticket's purchase order: not attached to any PO.",
  unknown_reference: "The reference does not name a ticket: not attached to any PO. The finance agents are told.",
  duplicate_invoice: "Duplicate invoice: this vendor already sent this invoice number. It was not saved again.",
  second_invoice: "A second, different invoice for the same purchase order (no partial invoices yet).",
  bank_change_requested: "The vendor asks to change bank details: never accepted by email; verify by phone.",
  vendor_gstin_not_on_record: "The vendor has no GSTIN in master data, so the invoice GSTIN was not compared.",
  ticket_closed: "The ticket was closed before the invoice was read.",
};

/** P3.1 fix 3: who wrote a note in the finance view. The requester's own actions (a delivery answer, a cancel, a
 *  cost confirmation) show "Requester", never "Agent". */
export function noteAuthor(note, ticket) {
  if (note?.author_type === "bot") return "Bot";
  if (ticket?.requester_id && note?.author_id === ticket.requester_id) return "Requester";
  return "Agent";
}

/** P3.1 fix 1: a flag of one email in the Mail simulator. "bank_details_sent" mentions the PDF only when a PDF was
 *  attached; a delivery + invoice PDF is kept (owner decision Q2b), a quote or PO reply PDF is not (rule A2).
 *  message: a simulator message ({kind, attachments}) or a saved-reply answer ({kind, has_pdf | attachments}). */
export function mailFlagText(flag, message) {
  if (flag !== "bank_details_sent") return quoteFlagText(flag);
  const known = message && ("has_pdf" in message || Array.isArray(message.attachments));
  const pdf = Boolean(message?.has_pdf) || (message?.attachments || []).length > 0;
  if (message?.kind === "delivery_invoice") {
    return pdf ? "Contains bank details: removed from the text. The invoice PDF is kept for finance agents only."
      : "Contains bank details: removed from the email text.";
  }
  if (known && !pdf) return "Vendor sent bank details: removed from the email text. Bank details are never accepted by email.";
  return quoteFlagText(flag);
}

/** P3.1: a delivery + invoice email that was not attached to any PO (red pill in the Mail simulator). */
export function isUnmatched(message) {
  if (message?.dismissed) return false;     // C1: a dismissed email is a record, no longer red
  return (message?.flags || []).some((f) => f === "unknown_reference" || f === "unknown_po_reference");
}

/** C1: the Mail simulator search query ("" -> no filter). */
export function mailSearchPath(text) {
  const q = String(text ?? "").trim().slice(0, 100);
  return q ? `/mail/simulator/messages?limit=100&q=${encodeURIComponent(q)}` : "/mail/simulator/messages?limit=100";
}

/** C1: finance agents dismiss a received email with no ticket. */
export function canDismissMail(roles, message) {
  return (roles || []).includes("finance_support_agent") && Boolean(message?.can_dismiss);
}

export function quoteFlagText(flag) {
  return FLAG_TEXT[flag] ?? flag;
}

/** The agent can correct fields and mark complete only on a quote that has been read and is not declined. */
export function canEditQuote(quote) {
  return Boolean(quote) && !["reading", "declined"].includes(quote.status);
}

const AGENT_ROLE = "finance_support_agent";
const MAIL_READERS = [AGENT_ROLE, "data_admin", "finance_admin", "auditor"];

/** Who may add a simulated vendor reply (owner decision B3, 27 Nov). */
export function canAddVendorReply(roles) {
  return roles.includes(AGENT_ROLE) || roles.includes(PROCUREMENT);
}

/** Who may read the simulator inbox (same list as P2P's MAIL_READERS). */
export function canReadMail(roles) {
  return roles.some((r) => MAIL_READERS.includes(r));
}

/** "RFQ RT0000012 / V0003: 2 each Laptop" -> "RT0000012 / V0003", or "" (same rule as P2P's find_reference). */
export function rfqReference(text) {
  const match = /\b(RT\d{7})\s*\/\s*([A-Z0-9][A-Z0-9_-]{0,29})\b/i.exec(text ?? "");
  return match ? `${match[1].toUpperCase()} / ${match[2].toUpperCase()}` : "";
}

/** P2.5: "Purchase order PO/2026-27/00001 / RT0000012" -> "PO/2026-27/00001 / RT0000012", or "" (same rule as
 *  P2P's find_po_reference: the RT number after the last " / ", the PO number before it; never an RFQ reference). */
export function poReference(text) {
  if (rfqReference(text)) return "";
  const match = /^\s*(?:re:\s*)?(?:purchase\s+order\s+)?(\S.*?)\s*\/\s*(RT\d{7})\s*$/i.exec(text ?? "");
  if (!match || !match[1].replace(/[/\s]/g, "")) return "";
  return `${match[1].trim()} / ${match[2].toUpperCase()}`;
}

/** P2.5a: the reference shown after a reply is saved: "PO/2026-27/00004 / RT0002535" for a PO reply,
 *  "RT0002535 / V0082" for an RFQ reply. P3.1: a delivery + invoice email with an unknown reference. */
export function savedReplyRef(done) {
  if ((done?.kind === "po_reply" || done?.kind === "delivery_invoice") && done.po_number) {
    return `${done.po_number} / ${done.ticket_number}`;
  }
  if (done?.kind === "delivery_invoice") {
    return done.ticket_number ? `${done.ticket_number} (unknown PO reference)` : "an unknown reference";
  }
  return `${done?.ticket_number} / ${done?.vendor_code}`;
}

/** P3.1: the Mail simulator's "Reply type". Empty = from the reference, as before. */
export const REPLY_KINDS = [
  { value: "", label: "Detect from the reference (quote or PO delivery date)" },
  { value: "quote", label: "Quote (reply to an RFQ)" },
  { value: "po_reply", label: "Delivery date (reply to a PO)" },
  { value: "delivery_invoice", label: "Delivered, invoice attached" },
];

/** P3.1: where the result of a saved reply shows in P2P tickets. */
export function savedReplyPlace(done) {
  if (done?.kind === "delivery_invoice") return done.po_number ? "Delivery and invoice" : "the work notes (unmatched)";
  return done?.kind === "po_reply" ? "Purchase order" : "RFQ";
}

/** The reference a vendor reply carries: an RFQ one or (P2.5) a PO one, or "". */
export function replyReference(text) {
  return rfqReference(text) || poReference(text);
}

/** P2.5: the outgoing emails a vendor may answer in the simulator (the RFQ and the purchase order). */
export function canReplyTo(message) {
  return message?.direction === "out" && (message.kind === "rfq" || message.kind === "po_sent");
}

export const MAX_PDF_MB = 5;   // P2P's QUOTE_PDF_MAX_MB default; P2P checks it again

/** Problem with the vendor reply form, or null. file: { name, size } or null. */
export function vendorReplyProblem(form, file) {
  if (form.kind === "delivery_invoice") {
    // P3.1: any reference is sent; an unknown one goes to the finance agents for review (never a guessed PO)
    if (!(form.reference ?? "").trim()) return "Give the PO reference (PO/2026-27/00001 / RT0000012).";
  } else if (!rfqReference(form.reference) && !poReference(form.reference)) {
    return "Give the RFQ reference (RT0000012 / V0003) or the PO reference (PO/2026-27/00001 / RT0000012).";
  }
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test((form.from_address ?? "").trim())) return "Give the sender's email address.";
  if (!(form.text ?? "").trim() && !file) return "Paste the email text or attach the PDF.";
  if (file && !/\.pdf$/i.test(file.name)) return "Only PDF files can be attached.";
  if (file && file.size > MAX_PDF_MB * 1024 * 1024) return `The PDF can be at most ${MAX_PDF_MB} MB.`;
  return null;
}

// ---------------------------------------------------------------- purchase order, stage 8 (Batch P2.4)
/** "2026-12-05" -> "05 Dec 2026" (the date as the PO prints it). */
export function poDate(iso) {
  if (!iso) return "–";
  const [y, m, d] = iso.split("-").map(Number);
  const month = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][m - 1];
  return `${String(d).padStart(2, "0")} ${month} ${y}`;
}

/** The PO panel's title pill: raised, on hold, or waiting (finance agents only; P2P sends po = null otherwise). */
export function poStateLabel(po) {
  if (!po) return null;
  if (po.state === "raised") return "Raised and emailed to the vendor";
  if (po.state === "on_hold") return `On hold: ${po.hold_label || "needs a person"}`;
  return "Not raised yet";
}

export function poTone(po) {
  return po?.state === "raised" ? "ok" : "warn";
}

/** "Raise PO again" only for the ASSIGNED agent (owner decision Q7), while the PO waits. */
export function canRetryPo(ticket, userId) {
  return isAssignedAgent(ticket, userId) && Boolean(ticket?.po?.can_retry) && ticket?.po?.state !== "raised";
}

/** The penalty line under the PO: "0.5% per day after 2 grace days, at most 10% (company default)". */
export function penaltyText(penalty) {
  if (!penalty) return "–";
  const grace = Number(penalty.grace_days) ? ` after ${penalty.grace_days} grace day${penalty.grace_days === 1 ? "" : "s"}` : "";
  const whose = penalty.source === "vendor" ? "vendor terms" : "company default";
  return `${Number(penalty.pct_per_day)}% per day${grace}, at most ${Number(penalty.max_pct)}% (${whose})`;
}

// ---------------------------------------------------------------- the vendor's delivery date (Batch P2.5)
const DATE_STATUS = {
  waiting: "Waiting for the vendor's date",
  confirmed: "Confirmed by the vendor",
  later: "Vendor's date is LATER than Deliver by",
  needs_review: "Vendor reply needs review",
};

export function deliveryDateLabel(po) {
  if (!po || po.state !== "raised") return null;
  const label = DATE_STATUS[po.delivery_date_status] ?? po.delivery_date_status;
  if (po.vendor_delivery_date && (po.delivery_date_status === "confirmed" || po.delivery_date_status === "later")) {
    // P2.5a: "Confirmed by the vendor" only when the vendor's reply gave the date
    const byAgent = Boolean(po.date_set_by) && po.date_set_by !== "bot";
    if (!byAgent) return `${label}: ${poDate(po.vendor_delivery_date)}`;
    const agentLabel = po.delivery_date_status === "confirmed" ? "Confirmed" : "LATER than Deliver by";
    return `${agentLabel}: ${poDate(po.vendor_delivery_date)} (set by the finance agent)`;
  }
  return label;
}

/** P2.5a: the flags of the latest PO reply. Red until the agent stored a date after it (P2P sends reviewed),
 *  then grey with "Reviewed:". */
export function replyFlagLines(reply) {
  return (reply?.flags || []).map((f) => reply.reviewed
    ? { flag: f, text: `Reviewed: ${quoteFlagText(f)}`, className: "muted small" }
    : { flag: f, text: quoteFlagText(f), className: "error-text small" });
}

export function deliveryDateTone(po) {
  if (po?.delivery_date_status === "confirmed") return "ok";
  if (po?.delivery_date_status === "later" || po?.delivery_date_status === "needs_review") return "bad";
  return "warn";
}

/** "Set delivery date" (owner decision Q5): the ASSIGNED agent, while the ticket is open. */
export function canSetDeliveryDate(ticket, userId) {
  return isAssignedAgent(ticket, userId) && ticket?.po?.state === "raised" && Boolean(ticket?.po?.can_set_date);
}

/** Problem with the Set delivery date form, or null. P2P checks the same again. */
export function deliveryDateProblem(value, reason, poDateIso) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value ?? "")) return "Pick the date.";
  if (poDateIso && value < poDateIso) return "The date must be on or after the PO date.";
  if (!(reason ?? "").trim()) return "Give a reason (for example: confirmed by phone).";
  if (reason.length > MAX_REASON) return `At most ${MAX_REASON} characters.`;
  return null;
}

/** "Request the vendor's quote" (P2.5): an approved sourcing ticket of the old flow, assigned agent only. */
export function canRequestQuote(ticket, userId) {
  return isAssignedAgent(ticket, userId) && waitsForPo(ticket);
}

/** The PDF download path in P2P (always a download: P2P sends Content-Disposition attachment). */
export function poPdfPath(ticketNumber, revision = null) {
  const base = `/tickets/${encodeURIComponent(ticketNumber)}/po/pdf`;
  return revision === null || revision === undefined ? base : `${base}?revision=${Number(revision)}`;
}

/** C3: "PO/2026-27/00001" Rev 1 -> "PO-2026-27-00001-Rev1.pdf" (Rev 0 = the plain name). */
export function poVersionFileName(poNumber, revision) {
  const base = poFileName(poNumber).replace(/[.]pdf$/, "");
  return revision ? `${base}-Rev${revision}.pdf` : `${base}.pdf`;
}

/** C3: only the ASSIGNED agent amends, and only while P2P says can_amend. */
export function canAmendPo(t, userId) {
  return Boolean(t?.po?.can_amend) && t?.assigned_agent_id === userId;
}

/** C3: the amend form body. Unchanged fields are left out; nothing changed -> null (the button stays off). */
export function amendBody(form, po) {
  const body = {};
  if (form.deliver_by && form.deliver_by !== po.deliver_by) body.deliver_by = form.deliver_by;
  const qty = String(form.quantity ?? "").trim();
  if (qty && Number(qty) !== Number(po.quantity)) body.quantity = qty;
  const address = String(form.delivery_address ?? "").trim();
  if (address && address !== po.delivery_address) body.delivery_address = address;
  if (!Object.keys(body).length) return null;
  return { ...body, reason: String(form.reason ?? "").trim() };
}

/** C3: problem text for the amend form, or null. */
export function amendProblem(form, po) {
  const qty = String(form.quantity ?? "").trim();
  if (qty && !(Number(qty) > 0 && Number(qty) <= Number(po.quantity))) {
    return `The quantity can only go down (more than 0, at most ${Number(po.quantity)}).`;
  }
  if (!amendBody(form, po)) return "Change Deliver by, the quantity or the delivery address.";
  if (!String(form.reason ?? "").trim()) return "Give a reason.";
  return null;
}

function poDateText(iso) {
  const d = new Date(`${iso}T00:00:00Z`);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
}

/** C3: one line per version ("Deliver by 5 Dec 2026 -> 10 Dec 2026; quantity 2 -> 1"); Rev 0 = "original". */
const EXPLAIN_REASONS = {
  chat_unavailable: "the AI is not reachable now",
  unparsed: "the AI answer could not be read",
  number_not_in_facts: "the AI used a number that is not in the facts",
  date_not_in_facts: "the AI used a date that is not in the facts",
  percent_not_in_facts: "the AI used a percentage that is not in the facts",
  vendor_code_missing: "the AI did not name the recommended vendor",
  unknown_code: "the AI named a code that is not in the facts",
  sentences: "the AI answer was too long",
  too_long: "the AI answer was too long",
  email_or_url: "the AI answer had an email or a link",
  empty: "the AI answer was empty",
};

/** C4: the grey line under the explanation. */
export function explanationLabel(e) {
  if (!e) return "";
  if (e.source === "ai") return "AI explanation, checked against the facts. Advice only; the rule decides.";
  const why = String(e.reason ?? "").startsWith("input_blocked") ? "the facts were blocked by the input guard"
    : EXPLAIN_REASONS[e.reason] ?? "no AI explanation";
  return `Plain explanation (${why}).`;
}

export function versionChangeText(changes) {
  return (changes || []).map((c) => {
    if (c.field === "deliver_by") return `Deliver by ${poDateText(c.old)} -> ${poDateText(c.new)}`;
    if (c.field === "quantity") return `quantity ${Number(c.old)} -> ${Number(c.new)}`;
    return "delivery address changed";
  }).join("; ") || "original";
}

/** "PO/2026-27/00001" -> "PO-2026-27-00001.pdf" (no slashes in a file name). */
export function poFileName(poNumber) {
  return `${String(poNumber || "purchase-order").replace(/[^A-Za-z0-9._-]+/g, "-")}.pdf`;
}

/** A sourcing RT after approval has no RFQ: procurement already gave the vendor and the cost (owner, 27 Nov). */
export function waitsForPo(ticket) {
  return ticket?.source === "non_catalogue" && ticket?.status === "in_progress" && !ticket?.rfq;
}

// ---------------------------------------------------------------- delivery and invoice, stage 9 (Batch P3.1)
const INVOICE_STATUS = { complete: "Complete", needs_review: "Needs review",
  superseded: "Superseded by a corrected invoice", set_aside: "Set aside" };   // P3.2: kept as records

export function invoiceStatusLabel(status) {
  return INVOICE_STATUS[status] ?? status;
}

export function invoiceTone(status) {
  if (status === "superseded" || status === "set_aside") return "";
  return status === "complete" ? "ok" : "bad";
}

/** The invoice's flags: red until the agent marks it reviewed, then grey "Reviewed: …" (like PO replies).
 *  P2P sends the text of each flag; "contains bank details" is always grey (owner decision Q2). */
export function invoiceFlagLines(inv) {
  const inactive = Boolean(inv?.superseded || inv?.set_aside);     // P3.2: a record only, never red
  const lines = (inv?.flags || []).map((f) => {
    const text = inv.flag_text?.[f] ?? quoteFlagText(f);
    const shown = text.charAt(0).toUpperCase() + text.slice(1);
    if (inactive) return { flag: f, text: shown, className: "muted small" };
    return inv.reviewed
      ? { flag: f, text: `Reviewed: ${shown}`, className: "muted small" }
      : { flag: f, text: shown, className: "error-text small" };
  });
  for (const f of inv?.info_flags || []) {        // P3.1 fix 2: grey info (e.g. no GSTIN in master data)
    const text = inv.flag_text?.[f] ?? quoteFlagText(f);
    lines.push({ flag: f, text: text.charAt(0).toUpperCase() + text.slice(1), className: "muted small" });
  }
  if (inv?.has_bank_details) {
    lines.push({ flag: "bank_details_sent", text: "Contains bank details (masked in the text; never shown or sent).",
      className: "muted small" });
  }
  return lines;
}

/** Every header value and every line value passes its check (Mark reviewed needs this; P2P checks it again). */
export function invoiceChecksOk(inv) {
  if (!inv) return false;
  const fields = (inv.fields || []).every((f) => f.check === "ok");
  const lines = (inv.lines || []).every((l) => Object.values(l.checks || {}).every((c) => c.check === "ok"));
  return fields && lines && (inv.lines || []).length > 0;
}

/** Correct, add a line and Mark reviewed: the ASSIGNED agent, while the ticket is open. */
export function canEditInvoice(ticket, userId) {
  return isAssignedAgent(ticket, userId) && Boolean(ticket?.delivery)
    && !["closed", "cancelled"].includes(ticket?.status);
}

export function canMarkReviewed(inv) {
  return Boolean(inv) && !inv.reviewed && (inv.status === "needs_review" || (inv.flags || []).length > 0);
}

/** "Record confirmation…": the ASSIGNED agent, only while no answer exists (P2P sends can_record). */
export function canRecordDelivery(ticket, userId) {
  return isAssignedAgent(ticket, userId) && Boolean(ticket?.delivery?.can_record);
}

export function invoicePdfPath(ticketNumber, invoiceId) {
  return `/tickets/${encodeURIComponent(ticketNumber)}/invoices/${encodeURIComponent(invoiceId)}/pdf`;
}

export function invoiceFileName(ticketNumber, invoiceId) {
  return `${ticketNumber}-invoice-${String(invoiceId).slice(0, 8)}.pdf`;
}

/** A line value with its check (or "–"). */
export function invoiceLineCheck(line, name) {
  return line?.checks?.[name] ?? { check: line?.[name] == null ? "missing" : "ok" };
}

export const DELIVERY_OUTCOMES = [
  { value: "received_ok", label: "Received and fine" },
  { value: "damaged", label: "Damaged" },
  { value: "wrong_item", label: "Wrong item" },
  { value: "short_quantity", label: "Short quantity" },
];

export function outcomeLabel(outcome) {
  return DELIVERY_OUTCOMES.find((o) => o.value === outcome)?.label ?? outcome;
}

/** My requests: the vendor said it is delivered and there is no answer yet (P2P sends delivery). */
export function canConfirmDelivery(ticket) {
  return Boolean(ticket?.delivery?.awaiting_confirmation);
}

/** Problem with a delivery answer, or null. P2P checks everything again.
 *  answer: { outcome, received_date, quantity_received, description, reason? }. */
export function deliveryAnswerProblem(answer, { ordered, today, needsReason = false } = {}) {
  if (!DELIVERY_OUTCOMES.some((o) => o.value === answer?.outcome)) return "Choose what happened.";
  const date = answer.received_date ?? "";
  if (date && !/^\d{4}-\d{2}-\d{2}$/.test(date)) return "Pick the date you received it.";
  if (date && today && date > today) return "The received date cannot be in the future.";
  if (answer.outcome === "short_quantity") {
    const q = Number(answer.quantity_received);
    if (answer.quantity_received === "" || answer.quantity_received == null || Number.isNaN(q)) {
      return "Give the quantity you received.";
    }
    if (q < 0 || (ordered != null && q >= Number(ordered))) {
      return `The quantity received must be 0 or more and less than the ${ordered} ordered.`;
    }
  }
  const description = (answer.description ?? "").trim();
  if (answer.outcome !== "received_ok" && !description) return "Describe the problem in a few words.";
  if (description.length > MAX_REASON) return `At most ${MAX_REASON} characters.`;
  if (needsReason && !(answer.reason ?? "").trim()) return "Give a reason (for example: confirmed by phone).";
  return null;
}

/** The JSON P2P gets (no empty strings; the received date defaults to today in P2P). */
export function deliveryAnswerBody(answer, { withReason = false } = {}) {
  const body = { outcome: answer.outcome };
  if (answer.received_date) body.received_date = answer.received_date;
  if (answer.outcome === "short_quantity") body.quantity_received = String(answer.quantity_received).trim();
  if ((answer.description ?? "").trim()) body.description = answer.description.trim();
  if (withReason) body.reason = (answer.reason ?? "").trim();
  return body;
}

/** "Received and fine on 28 Nov 2026 · recorded by Asha on behalf of Ravi (confirmed by phone)". */
export function confirmationText(c) {
  if (!c) return null;
  let text = `${outcomeLabel(c.outcome)} · received on ${poDate(c.received_date)}`;
  const short = (c.lines || []).find((l) => l.condition === "short");
  if (short) text += ` · ${short.quantity_received} of ${short.quantity_ordered}`;
  if (c.recorded_by_type === "agent") {
    text += ` · recorded by ${c.recorded_by_name || "the finance agent"} on behalf of ${c.on_behalf_of_name || "the requester"}`;
    if (c.reason) text += ` (${c.reason})`;
  } else {
    text += " · answered by the requester";
  }
  return text;
}

/** Today in India as YYYY-MM-DD (P2P uses the IST date for the default and the "not in the future" rule). */
export function todayIst(now = new Date()) {
  const ist = new Date(now.getTime() + (330 + now.getTimezoneOffset()) * 60000);
  const p = (n) => String(n).padStart(2, "0");
  return `${ist.getFullYear()}-${p(ist.getMonth() + 1)}-${p(ist.getDate())}`;
}

// ---------------------------------------------------------------- finalise, stage 7 (Batch P2.3)
const SELECTION_LABELS = {
  no_usable_quote: "No usable quote",
  recommended: "Recommended, waiting for you",
  on_hold_budget: "On hold: budget short",
  awaiting_reapproval: "Waiting for the partner (round 2)",
  ready_for_po: "Finalised, ready for the PO",
  po_on_hold: "Finalised, PO on hold",
  po_raised: "PO raised",
  closed: "Closed",
  superseded: "Replaced by fresh quotes",                        // P2.5: the quote expired before the PO
  awaiting_approval: "Waiting for the requester and the partner", // P2.5: a sourcing quote, before approval
};
/** Every selection status P2P can send (P2.5 label test: a raw status must never show). */
export const SELECTION_STATUSES = Object.keys(SELECTION_LABELS);

/** P2.3a: a recommendation waits for the ASSIGNED agent: "you" for them, their name for everyone else. */
export function selectionLabel(status, waitingFor = "you") {
  if (status === "recommended") return `Recommended, waiting for ${waitingFor || "the assigned agent"}`;
  return SELECTION_LABELS[status] ?? status;
}

/** P2.3a: the red "fewer than 3 vendors asked" line only while the RFQ and the ticket are still open. */
export function showFewerVendors(rfq, ticket) {
  if (!rfq?.below_minimum || rfq.status === "closed") return false;
  return ticket?.status !== "closed" && ticket?.status !== "cancelled";
}

/** P2.3a (owner 28 Nov): 409 (already recommended, RFQ closed, quote expired…) and 404 mean the screen is old,
 *  so the ticket is loaded again. 400, 403 and 422 stay next to the form with what the user typed. */
export function shouldReload(err) {
  return err?.status === 409 || err?.status === 404;
}

export function selectionTone(status) {
  if (status === "ready_for_po" || status === "po_raised") return "ok";
  if (status === "closed" || status === "no_usable_quote") return "bad";
  if (status === "recommended") return "info";
  return "warn";
}

/** Stage 7 actions are for the ASSIGNED finance agent only (owner decision 28 Nov). */
export function isAssignedAgent(ticket, userId) {
  return Boolean(ticket?.assigned_agent_id) && ticket.assigned_agent_id === userId;
}

/** The agent can finalise while a recommendation is waiting. */
export function canFinalise(ticket, userId) {
  return isAssignedAgent(ticket, userId) && ticket?.rfq?.selection?.status === "recommended";
}

/** Problem with a finalise choice, or null: another quote than the recommended one needs a reason. */
export function finaliseProblem(quoteId, recommendedId, reason) {
  if (!quoteId) return "Choose a quote.";
  if (quoteId !== recommendedId && !(reason ?? "").trim()) return "Give a reason for not taking the recommended quote.";
  if ((reason ?? "").length > MAX_REASON) return `At most ${MAX_REASON} characters.`;
  return null;
}

/** P2.5a: the stored signed % in words (same as P2P's check.change_text): "-1.25" -> "1.25% below the approved
 *  amount", "10.01" -> "10.01% above the approved amount", 0 -> "same as the approved amount". */
export function changeText(pct) {
  if (pct == null || pct === "") return "";
  const value = Number(pct);
  if (!Number.isFinite(value)) return "";
  if (value === 0) return "same as the approved amount";
  return `${Math.abs(value).toFixed(2)}% ${value < 0 ? "below" : "above"} the approved amount`;
}

/** What the partner sees in round 2 (owner decision Q4). */
export function round2Lines(r) {
  if (!r) return [];
  return [
    `Second approval: approved before ${rupees(r.approved_amount)} excl. GST.`,
    `Final quote ${rupees(r.amount_excl_gst)} excl. GST (${rupees(r.amount_incl_gst)} incl. GST), ${changeText(r.increase_pct)}.`,
    `Vendor ${r.vendor_code} ${r.vendor_name}; ${r.quotes_compared} usable quote${r.quotes_compared === 1 ? "" : "s"} compared.`,
    r.followed_recommendation ? "The finance agent took the recommended quote."
      : `Not the recommended quote (${r.recommended_vendor_code}). Reason: ${r.reason}`,
  ];
}

// ---------------------------------------------------------------- three-way match, stage 10 (Batch P3.2)
const MATCH_WAITING = {
  no_invoice: "Waiting for the vendor's invoice.",
  invoice_needs_review: "Waiting: the invoice needs review (correct it or mark it reviewed).",
  second_invoice: "Waiting: a second invoice for this PO must be set aside first.",
  delivery_not_confirmed: "Waiting for the requester's delivery confirmation.",
};

/** Why the match has not run yet (P2P sends match.waiting), or "". */
export function matchWaitingText(reason) {
  return reason ? (MATCH_WAITING[reason] ?? reason) : "";
}

const MONEY_ROWS = ["unit_price", "grand_total"];

/** A value of the Match table: money in ₹, GST with %, conditions in words, "–" when empty. */
export function matchValue(row, key) {
  const value = row?.[key];
  if (value == null || value === "") return "–";
  // After "Close undelivered quantity" the match expects the quantity received (same words as P2P's notes/emails)
  if (key === "po" && row.expected != null) {
    if (row.field === "quantity") return `expected ${row.expected} (PO ${value}, ${row.closed} closed)`;
    if (row.field === "grand_total") return `expected ${rupees(row.expected)} (PO ${rupees(value)})`;
  }
  if (MONEY_ROWS.includes(row.field)) return rupees(value);
  if (row.field === "gst_percent") return `${value}%`;
  if (row.field === "condition") return String(value).replace("_", " ");
  return String(value);
}

const EX_KINDS = { mismatch: "Invoice does not match", short: "Short quantity", return: "Return and replacement" };

export function exceptionKindLabel(kind) {
  return EX_KINDS[kind] ?? kind;
}

/** "Open" / "Resolved: match passed" / "Resolved by the agent". */
export function exceptionStatusText(ex) {
  if (!ex) return "";
  if (ex.status === "open") return "Open";
  return ex.resolution === "match_passed" ? "Resolved: match passed" : "Closed by the agent's decision";
}

/** My requests, plain words only (no amounts, no vendor): what the three-way match means for the requester. */
const MATCH_STATES = {
  matched_closed: "Delivered and matched; this request is closed.",
  closed: "This request is closed.",
  vendor_correcting: "The vendor is correcting the invoice.",
  short_waiting: "We have asked the vendor about the missing quantity.",
  return_replace: "The item will be returned and replaced.",
};

export function matchStateText(state) {
  return state ? (MATCH_STATES[state] ?? "") : "";
}

/** P3.2 small item (a): a ticket that went back to procurement still shows its old, closed sourcing RFQ; its
 *  Finalise box is the PREVIOUS round, not the current one. */
export function isPreviousRound(ticket) {
  return Boolean(ticket?.sourcing?.returned) && ticket?.rfq?.status === "closed";
}

/** How the EX panel shows its differences: red while open; resolved by the match -> a grey "Earlier runs" list
 *  under "Resolved: the match passed on <date>"; closed by the agent -> grey "Differences when closed". */
export function exceptionDifferences(ex, day = (iso) => iso) {
  if (!ex || ex.status === "open") {
    return { mode: "open", heading: `Differences (latest run, round ${ex?.last_match?.round ?? "–"})`,
      className: "error-text small", resolvedText: null };
  }
  if (ex.resolution === "match_passed") {
    return { mode: "passed", heading: "Earlier runs", className: "muted small",
      resolvedText: `Resolved: the match passed on ${day(ex.resolved_at)}` };
  }
  return { mode: "agent", heading: "Differences when closed", className: "muted small", resolvedText: null };
}

/** P3.2: the current invoice(s) first; superseded and set-aside ones go under a collapsed "Earlier invoices". */
export function splitInvoices(invoices) {
  const inactive = (inv) => inv.superseded || inv.set_aside;
  return { current: (invoices || []).filter((i) => !inactive(i)), earlier: (invoices || []).filter(inactive) };
}

const LINK_LABELS = { rt: "Request", procurement: "Procurement ticket", finance_tracking: "Finance tracking",
  exception: "Exception" };

/** A linked ticket in plain words, named by what the OTHER ticket is: "Finance tracking FT0000167". */
export function linkLabel(link) {
  return `${LINK_LABELS[link?.ticket_type] ?? "Ticket"} ${link?.ticket_number ?? ""}`.trim();
}

/** Problem with a reason typed for an EX action, Set aside or Dismiss, or null. */
export function reasonProblem(reason) {
  const text = (reason ?? "").trim();
  if (!text) return "Give a reason.";
  if (text.length > MAX_REASON) return `At most ${MAX_REASON} characters.`;
  return null;
}

/** Path of an EX action ("resolve", "email-vendor", "return", "delivered", "rest-coming", "close-undelivered"). */
export function exceptionPath(number, action) {
  return `/tickets/${encodeURIComponent(number)}/exception/${action}`;
}

// ---------------------------------------------------------------- Approvals tab (Batch P1.6)
export const MAX_REASON = 500;   // same limit as P2P

const APPROVAL_LABELS = {
  pending: "Waiting for you",
  approved: "Approved",
  rejected: "Rejected",
  expired: "Closed without approval",
};

export function approvalLabel(status) {
  return APPROVAL_LABELS[status] ?? status;
}

export function approvalTone(status) {
  if (status === "approved") return "ok";
  if (status === "rejected" || status === "expired") return "bad";
  return "warn";
}

/** A pending approval can be decided; one on hold (owner check failed) is shown but P2P will refuse it. */
export function canDecide(approval) {
  return approval?.approval_status === "pending";
}

/** Problem with a rejection reason, or null. P2P checks the same rule again. */
export function rejectReasonProblem(reason) {
  const text = (reason ?? "").trim();
  if (!text) return "Please give a reason; it is shared with the requester.";
  if (text.length > MAX_REASON) return `At most ${MAX_REASON} characters.`;
  return null;
}

/** "Estimated cost ₹1,60,000 (GST extra)" or "Final quoted cost …". */
export function approvalAmountText(approval) {
  const label = approval?.amount_basis === "final_quote" ? "Final quoted cost" : "Estimated cost";
  return `${label} ${rupees(approval?.amount)} (GST extra)`;
}

// ---------------------------------------------------------------- payment and close (Batch P4.1)

const PAYMENT_STATES = {
  waiting: ["Waiting for the match", "warn"],
  ready: ["Ready for payment", "ok"],
  due_soon: ["Due soon", "warn"],
  overdue: ["Overdue", "bad"],
  paid: ["Paid", "ok"],
  cancelled: ["Cancelled: nothing to pay", "bad"],
};

/** The FT panel's status pill: Ready for payment / Due soon / Overdue / Paid (P2P works the state out). */
export function paymentStateLabel(state) {
  return PAYMENT_STATES[state]?.[0] ?? state ?? "–";
}

export function paymentTone(state) {
  return PAYMENT_STATES[state]?.[1] ?? "warn";
}

/** The payable as table rows: gross, penalty (days, rate, cap), waived, deductions, net. */
export function payableLines(p) {
  if (!p) return [];
  const rows = [{ label: "Gross (invoice incl. GST)", value: rupees(p.gross) }];
  if (Number(p.penalty) > 0) {
    rows.push({ label: `Late penalty: ${p.days_late} day${p.days_late === 1 ? "" : "s"} × ${Number(p.rate)}%/day, `
      + `max ${Number(p.cap_pct)}%, on ${rupees(p.taxable)} excl. GST`, value: `− ${rupees(p.penalty)}` });
    if (Number(p.waived) > 0) rows.push({ label: "Penalty waived", value: `+ ${rupees(p.waived)}` });
  } else {
    rows.push({ label: `Late penalty (delivered ${poDate(p.received_date)}, Deliver by ${poDate(p.deliver_by)}`
      + ` + ${p.grace_days} grace days)`, value: "none" });
  }
  if (Number(p.deductions) > 0) rows.push({ label: "Other deductions", value: `− ${rupees(p.deductions)}` });
  rows.push({ label: "Net payable", value: rupees(p.net), strong: true });
  return rows;
}

/** UTR / payment reference: letters and digits only, 6 to 30 (P2P checks the same rule). */
export function utrProblem(utr) {
  const text = (utr ?? "").trim();
  if (!text) return "Give the UTR / payment reference.";
  if (!/^[A-Za-z0-9]{6,30}$/.test(text)) return "UTR: letters and digits only, 6 to 30.";
  return null;
}

function cents(value) {
  return Math.round(Number(value) * 100);
}

/** True when the amount typed ("1,77,000" is fine) is not the net payable (then a reason is needed). */
export function amountDiffers(amount, net) {
  const value = moneyValue(amount);
  if (value === null) return false;
  return cents(value) !== cents(net);
}

/** Record payment prefill: while the agent has not typed in the amount box, it follows the net payable (so a
 *  waiver or deduction added or withdrawn never makes the "Why it differs" box appear by mistake). */
export function prefilledAmount(current, typed, net) {
  return typed ? current : (net ?? "");
}

/** Problem with the Record payment form, or null. Same rules as P2P (it checks them again). */
export function paymentProblem({ paidOn, amount, utr, reason, note }, finance, today = todayIst()) {
  const p = finance?.payable;
  if (!p) return "Not ready for payment yet.";
  if (!/^\d{4}-\d{2}-\d{2}$/.test(paidOn || "")) return "Give the date it was paid.";
  if (paidOn > today) return "Paid on cannot be in the future.";
  if (finance.invoice_date && paidOn < finance.invoice_date) return "Paid on cannot be before the invoice date.";
  const money = parseMoney(amount);
  if (money.problem) return `Amount paid: ${money.problem}`;
  if (money.value === null) return "Give the amount paid.";
  if (cents(money.value) > cents(p.gross)) return `Amount paid cannot be more than the invoice total ${rupees(p.gross)}.`;
  const utrText = utrProblem(utr);
  if (utrText) return utrText;
  if (amountDiffers(amount, p.net) && !(reason ?? "").trim()) {
    return `The amount differs from the net payable ${rupees(p.net)}: give a reason.`;
  }
  if (!finance.match_passed && Number(p.deductions) <= 0 && !(note ?? "").trim()) {
    return "Match not passed: add a deduction or a note first.";
  }
  return null;
}

/** Problem with a waiver or deduction amount, or null. */
export function adjustmentProblem(amount, max, reason) {
  const money = parseMoney(amount);
  if (money.problem) return money.problem;
  if (money.value === null || Number(money.value) <= 0) return "Give an amount.";
  if (cents(money.value) > cents(max)) return `At most ${rupees(max)}.`;
  return reasonProblem(reason);
}

const ADJUSTMENT_LABELS = { penalty_waiver: "Penalty waived", deduction: "Deduction", reversal: "Payment reversed" };

export function adjustmentLabel(kind) {
  return ADJUSTMENT_LABELS[kind] ?? kind;
}

/** "4.2 / 5" or "No rating yet" (vendor rating from paid orders, P4.1). */
export function ratingText(rating) {
  return rating == null || rating === "" ? "No rating yet" : `${Number(rating).toFixed(1)} / 5`;
}

/** One line of the Payments due list: "due 28 Dec 2026 · ₹14,160 · Due soon". */
export function paymentDueText(t) {
  return `due ${poDate(t.due_date)} · ${rupees(t.net)} · ${paymentStateLabel(t.payment_state)}`;
}

/** The Reassign box: P2P sends `reassignable` (an open RT, or an open FT whose RT is closed or cancelled; owner
 *  decision 29 Nov). Older answers without it: open RTs only. */
export function canReassignTicket(ticket) {
  if (!ticket) return false;
  if (typeof ticket.reassignable === "boolean") return ticket.reassignable;
  return ticket.ticket_type === "rt" && !["closed", "cancelled"].includes(ticket.status);
}

// ---------------------------------------------------------------- context builder (Batch P4.2, finance agents only)
// P2P sends `context` and `decisions` on GET /tickets/{n} to finance agents only (null for procurement). Advice
// and evidence only: nothing here chooses, approves, matches or pays.

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** Finalise box line under a quote: "Vendor history: 4 paid orders, 3 on time, 1 exception, rating 4.2 / 5". */
export function vendorHistoryText(history) {
  if (!history) return null;
  if (!history.paid_orders) return "Vendor history: no paid orders yet";
  const parts = [plural(history.paid_orders, "paid order"), `${history.on_time} on time`,
    `${history.first_match_passed} matched first time`, plural(history.exceptions, "exception")];
  if (history.mismatches_6m) parts.push(`${plural(history.mismatches_6m, "mismatch", "mismatches")} in 6 months`);
  return `Vendor history: ${parts.join(", ")}, rating ${ratingText(history.rating)}`;
}

/** Delivery and invoice panel, grey: the PO vendor had failed matches on other requests in the last 6 months. */
export function mismatchWarning(warning) {
  if (!warning?.mismatches_6m) return null;
  const last = warning.last_mismatch_at ? ` (last on ${poDate(warning.last_mismatch_at.slice(0, 10))})` : "";
  return `Vendor ${warning.vendor_code} had ${plural(warning.mismatches_6m, "mismatch", "mismatches")} on other `
    + `requests in the last ${warning.months ?? 6} months${last}. Check this invoice carefully; this is advice only.`;
}

/** Next to the estimate: "Last paid price: ₹75,000 per unit (V0003, paid 20 Nov 2026). For information; ..." */
export function lastPaidText(lastPaid) {
  if (!lastPaid?.length) return null;
  const [p] = lastPaid;
  const more = lastPaid.length > 1
    ? ` Earlier: ${lastPaid.slice(1).map((x) => `${rupees(x.unit_price)} (${x.vendor_code})`).join(", ")}.` : "";
  return `Last paid price: ${rupees(p.unit_price)} per unit excl. GST (${p.vendor_code}, paid ${poDate(p.paid_on)}).`
    + `${more} For information; the estimate is unchanged.`;
}

/** Decision history rows: when, who, what, reason (newest first, as P2P sends them). */
export function decisionLines(decisions) {
  return (decisions || []).map((d) => ({
    at: d.at, who: d.who || (d.by_type === "bot" ? "Bot" : "A person"), what: d.what,
    reason: d.reason ? `Reason: ${d.reason}` : null,
  }));
}

/** The line under the Reassign title: an FT on its own takes its open EX with it. */
export function reassignHint(ticket) {
  return ticket?.ticket_type === "finance_tracking"
    ? "The request is closed, so this finance tracking ticket (and any open exception) moves on its own. The new "
      + "agent records the payment."
    : null;
}
