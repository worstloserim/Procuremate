// C2: helpers for the auditor's read-only Audit trail page (P2P GET /audit/events and /audit/events.csv).
// Kept free of React and of window, so node --test can test it.

export const AUDIT_FILTERS = [
  ["ticket", "Ticket (RT, PT, FT or EX)"], ["po", "PO number"], ["vendor", "Vendor code"],
  ["project", "Project code"], ["person", "Person (user id)"], ["event_type", "Event type"],
  ["date_from", "From (IST)"], ["date_to", "To (IST)"],
];

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Problem text for the form, or null. Only the person filter has a fixed shape. */
export function auditFilterProblem(filters) {
  const person = String(filters?.person ?? "").trim();
  if (person && !UUID.test(person)) return "Person must be a user id (for example 3f2a…-…); name search comes later.";
  if (filters?.date_from && filters?.date_to && filters.date_to < filters.date_from) return "'To' is before 'From'.";
  return null;
}

/** "?ticket=RT1&vendor=V1" from the filled filters (empty ones are left out), plus paging. */
export function auditQuery(filters, { beforeId = null, limit = 100 } = {}) {
  const params = new URLSearchParams();
  for (const [key] of AUDIT_FILTERS) {
    const value = String(filters?.[key] ?? "").trim();
    if (value) params.set(key, value);
  }
  if (beforeId) params.set("before_id", String(beforeId));
  if (limit) params.set("limit", String(limit));
  return `?${params.toString()}`;
}

export function auditPath(filters, paging) {
  return `/audit/events${auditQuery(filters, paging)}`;
}

/** The CSV export uses the same filters, no paging (the server keeps at most 10,000 rows). */
export function auditCsvPath(filters) {
  return `/audit/events.csv${auditQuery(filters, { limit: 0 })}`.replace(/\?$/, "");
}

const SKIP = new Set(["ticket_number"]);

/** One short line per event: the first few payload fields, ids shortened, user ids shown as names when known. */
export function eventSummary(event, names = {}) {
  const parts = [];
  for (const [key, value] of Object.entries(event?.payload ?? {})) {
    if (SKIP.has(key) || value === null || value === undefined || typeof value === "object") continue;
    const text = String(value);
    const shown = names[text] ?? (UUID.test(text) ? `${text.slice(0, 8)}…` : text);
    parts.push(`${key.replaceAll("_", " ")}: ${shown}`);
    if (parts.length === 4) break;
  }
  return parts.join(" · ");
}

/** "p2p.quote_finalised" -> "quote finalised". */
export function eventLabel(type) {
  return String(type ?? "").replace(/^p2p\./, "").replaceAll("_", " ");
}
