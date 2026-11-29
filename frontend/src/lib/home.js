// U1: what the Home page shows per role, from existing lists only (owner decision: no new endpoint;
// the "attention" flags come from GET /tickets, decision Q4).

const CLOSED = ["closed", "cancelled"];
const AGENT = "finance_support_agent";

/** Which Home cards a user gets. Everyone has "requests" (My requests is open to every signed-in user). */
export function homeCards(roles) {
  const cards = ["requests"];
  if (roles.includes(AGENT)) cards.push("agent");
  if (roles.includes("partner")) cards.push("approvals");
  if (roles.includes("procurement")) cards.push("sourcing");
  return cards;
}

/** The requester's open requests, newest first, each with its latest update (the last customer note). */
export function openRequests(tickets) {
  return (tickets || []).filter((t) => !CLOSED.includes(t.status)).map((t) => ({
    ...t, latest: (t.customer_notes || []).at(-1) ?? null,
  }));
}

export const ATTENTION_LABELS = {
  recommended: "Quote recommended: finalise it",
  po_on_hold: "PO on hold",
  quote_needs_review: "Vendor quote needs review",
  po_date_needs_review: "Vendor's PO reply needs review",
  invoice_needs_review: "Invoice needs review",                     // P3.1
  delivery_unconfirmed: "Delivery not confirmed by the requester",  // P3.1: after the day-4 email
  exception_open: "Exception open: match failed",                   // P3.2
  return_pending: "Return to record",                               // P3.2: damaged / wrong item
  payment_overdue: "Payment overdue: pay and record it",            // P4.1: the day after the due date
};

/** P4.1: the agent's "Payments due in 3 days" card (P2P's state due_soon: the 3-day reminder has gone). */
export function paymentsDueSoon(tickets) {
  return (tickets || []).filter((t) => t.payment_state === "due_soon");
}

/** P4.1: the agent's "Overdue payments" card. */
export function overduePayments(tickets) {
  return (tickets || []).filter((t) => t.payment_state === "overdue");
}

/** P3.1: the requester's "Please confirm delivery" card (P2P sends delivery.awaiting_confirmation). */
export function deliveryWaiting(tickets) {
  return (tickets || []).filter((t) => t.delivery?.awaiting_confirmation && !CLOSED.includes(t.status));
}

export function attentionText(flags) {
  return (flags || []).map((f) => ATTENTION_LABELS[f] ?? f).join(" · ");
}

/** Tickets assigned to me that wait for me (P2P sends the flags; an empty list means nothing waits). */
export function waitingForMe(tickets) {
  return (tickets || []).filter((t) => (t.attention || []).length > 0 && !CLOSED.includes(t.status));
}

/** Procurement: sourcing tickets that are open (no vendor yet, or back after a decline). */
export function sourcingWaiting(tickets) {
  return (tickets || []).filter((t) => t.source === "non_catalogue" && t.sourcing?.status === "open"
    && !CLOSED.includes(t.status));
}

/** "Good morning" / "Good afternoon" / "Good evening" by the local hour. */
export function greeting(hour) {
  if (hour < 12) return "Good morning";
  if (hour < 17) return "Good afternoon";
  return "Good evening";
}

export const PURCHASE_PROMPT = "I want to raise a purchase request";
