// P2P tickets: small helpers for the My requests and P2P tickets pages (Batch P1.5).
// Kept free of React so they can be tested with node --test.

export const TICKET_STATUSES = [
  "new", "awaiting_partner_approval", "awaiting_vendor_details", "in_progress", "pending", "closed", "cancelled",
];

const STATUS_LABELS = {
  new: "New",
  awaiting_partner_approval: "Awaiting partner approval",
  awaiting_vendor_details: "Awaiting vendor details",
  in_progress: "In progress",
  pending: "Pending",
  closed: "Closed",
  cancelled: "Cancelled",
};

/** "awaiting_partner_approval" -> "Awaiting partner approval" */
export function statusLabel(status) {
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

/** Only finance agents reassign tickets and write customer notes (procurement: work notes only). */
export function canReassign(roles) {
  return roles.includes(AGENT);
}

export function canCustomerNote(roles) {
  return roles.includes(AGENT);
}

/** Query string for GET /tickets from the page's filters. Procurement never sends a type (P2P forces PT). */
export function ticketQuery(filters, roles) {
  const params = new URLSearchParams();
  if (filters.type && canReassign(roles)) params.set("type", filters.type);
  if (filters.status) params.set("status", filters.status);
  if (filters.mine) params.set("mine", "true");
  if (filters.includeClosed) params.set("include_closed", "true");
  const text = params.toString();
  return text ? `/tickets?${text}` : "/tickets";
}

/** Who a ticket is assigned to, by name when the agent list knows them. */
export function agentName(agentId, agents) {
  if (!agentId) return "Unassigned";
  const agent = (agents || []).find((a) => a.user_id === agentId);
  return agent ? agent.full_name : `${agentId.slice(0, 8)}…`;
}

/** Money from P2P ("160000.00") in Indian format, or "–". */
export function rupees(value) {
  if (value == null || value === "") return "–";
  return `₹${Number(value).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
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
