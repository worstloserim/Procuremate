// P2P tickets: small helpers for the My requests and P2P tickets pages (Batch P1.5).
// Kept free of React so they can be tested with node --test.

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

/** Only finance agents reassign tickets. */
export function canReassign(roles) {
  return roles.includes(AGENT);
}

/** Customer notes: finance agents on every ticket; procurement only on the RTs it sources (P1.7). */
export function canCustomerNote(roles, ticket) {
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
  if (filters.type && canReassign(roles)) params.set("type", filters.type);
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
  { id: "vendor-found", label: "Vendor found...", help: "Sends the cost to the requester to confirm." },
];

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

/** "RFQ round 1 · 2 of 3 vendors asked · 0 quotes received · below minimum" */
export function rfqHeader(rfq) {
  if (!rfq) return "";
  const parts = [`RFQ round ${rfq.round}`, `${rfq.vendors_asked} of ${rfq.min_quotes} vendors asked`,
    `${rfq.received} quote${rfq.received === 1 ? "" : "s"} received`];
  if (rfq.below_minimum) parts.push("below minimum");
  return parts.join(" · ");
}

/** A sourcing RT after approval has no RFQ: procurement already gave the vendor and the cost (owner, 27 Nov). */
export function waitsForPo(ticket) {
  return ticket?.source === "non_catalogue" && ticket?.status === "in_progress" && !ticket?.rfq;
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
