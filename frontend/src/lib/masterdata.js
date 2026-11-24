// Small pure helpers for the Data admin page (P2P master data, docs/P2P_DESIGN.md sections 2, 3, 8).
// Kept out of the page so node --test can check them without a browser.

// Tabs and who sees them. This only tidies the page: the P2P service checks the role on every call.
export const TABS = [
  { id: "projects", label: "Projects", roles: ["data_admin"] },
  { id: "items", label: "Items", roles: ["data_admin"] },
  { id: "vendors", label: "Vendors", roles: ["data_admin", "procurement"] },
  { id: "vendor_items", label: "Vendor-items", roles: ["data_admin", "procurement"] },
  // P1.3c
  { id: "penalty_terms", label: "Penalty terms", roles: ["data_admin"] },
  { id: "finance_agents", label: "Finance agents", roles: ["data_admin"] },
  { id: "company", label: "Company", roles: ["data_admin"] },
  { id: "mailbox", label: "Mailbox", roles: ["data_admin"] },
];

export function tabsFor(roles) {
  return TABS.filter((tab) => tab.roles.some((r) => roles.includes(r)));
}

const blank = (v) => v === undefined || v === null || String(v).trim() === "";

/**
 * The JSON body for a form.
 * Create (no original): blank fields are left out, so the backend uses its default (or makes a vendor code).
 * Edit (original given): only the fields that changed; a field emptied by the user is sent as null (cleared).
 */
export function formBody(fields, values, original = null) {
  const body = {};
  for (const f of fields) {
    if (f.readOnly || (original && f.createOnly)) continue;
    const value = values[f.name];
    if (!original) {
      if (!blank(value)) body[f.name] = String(value).trim();
      continue;
    }
    const before = blank(original[f.name]) ? "" : String(original[f.name]).trim();
    const after = blank(value) ? "" : String(value).trim();
    if (after !== before) body[f.name] = after === "" ? null : after;
  }
  return body;
}

/** The status toggle: projects and tasks are closed / reopened, finance agents away / active,
 * the rest made inactive / active. Never deleted. */
export function statusAction(entity, status) {
  if (entity === "project" || entity === "task") {
    return status === "active" ? { status: "closed", label: "Close" } : { status: "active", label: "Reopen" };
  }
  if (entity === "finance_agent") {
    return status === "active" ? { status: "away", label: "Mark away" } : { status: "active", label: "Mark active" };
  }
  return status === "active"
    ? { status: "inactive", label: "Make inactive" }
    : { status: "active", label: "Make active" };
}

/** The existing vendor from a 409 possible_duplicate answer ({vendor_code, name, status}), else null. */
export function duplicateOf(error) {
  if (!error || error.status !== 409 || error.code !== "possible_duplicate") return null;
  return error.details?.vendor_code ? error.details : null;
}

/** The [{row, column, message}] list from a 422 csv_invalid answer, else an empty list. */
export function csvRowErrors(error) {
  if (!error || error.code !== "csv_invalid" || !Array.isArray(error.errors)) return [];
  return error.errors;
}

/** ["name: is required", ...] from a 422 invalid_fields answer, so the form can say which field is wrong. */
export function fieldErrors(error) {
  const list = error?.details?.errors;
  return Array.isArray(list) ? list.map((e) => (e.field ? `${e.field}: ${e.message}` : e.message)) : [];
}

/** Indian style money: "1,20,000.50". */
export function inr(value) {
  const n = Number(value);
  if (value === null || value === undefined || value === "" || Number.isNaN(n)) return "–";
  return n.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

/** "Name (email)" for a project owner. partners = null when the list could not be loaded. */
export function partnerLabel(id, partners) {
  if (!id) return "–";
  if (!partners) return `${String(id).slice(0, 8)}…`;
  const p = partners.find((x) => x.id === id);
  return p ? `${p.full_name} (${p.email})` : "not an active partner";
}

/** A finance agent row: "Name (email)", or why there is no name (P1.3c). */
export function agentLabel(agent) {
  if (agent.full_name) return `${agent.full_name} (${agent.email})`;
  const id = `${String(agent.user_id).slice(0, 8)}…`;
  if (agent.role_ok === false) return `${id} — not an active finance agent in Identity`;
  return `${id} — name unavailable (Identity not reachable)`;
}

// ---------------------------------------------------------------- PO number format (company details)
// Same rules as services/p2p/app/masterdata/fields.py (po_format, po_number). The backend checks again on save.
const PO_TOKEN = /\{([A-Z]+)(?::(\d+))?\}/g;
const PO_LITERAL = /^[A-Za-z0-9/_.-]*$/;
export const PO_FORMAT_DEFAULT = "PO/{FY}/{SEQ:5}";

/** Indian financial year, April to March: 31 Mar 2026 -> "2025-26", 1 Apr 2026 -> "2026-27". */
export function financialYear(date) {
  const start = date.getMonth() >= 3 ? date.getFullYear() : date.getFullYear() - 1;
  return `${start}-${String((start + 1) % 100).padStart(2, "0")}`;
}

/** Why a PO number format is not allowed, or null when it is fine. */
export function poFormatProblem(format) {
  const s = String(format ?? "").trim();
  if (s.length > 40) return "at most 40 characters";
  let seq = 0;
  for (const [whole, name, digits] of s.matchAll(PO_TOKEN)) {
    if (name === "SEQ") {
      if (digits === undefined || Number(digits) < 1 || Number(digits) > 9) {
        return "write the sequence as {SEQ:n} with n from 1 to 9, for example {SEQ:5}";
      }
      seq += 1;
    } else if (!["YYYY", "YY", "MM", "FY"].includes(name) || digits !== undefined) {
      return `unknown part ${whole}; use {YYYY}, {YY}, {MM}, {FY} or {SEQ:n}`;
    }
  }
  if (seq !== 1) return "must contain {SEQ:n} exactly once, for example PO/{FY}/{SEQ:5}";
  if (!PO_LITERAL.test(s.replace(PO_TOKEN, ""))) return "outside the {...} parts use only letters, digits, / - _ .";
  return null;
}

/** The PO number for a sequence value and date, or null when the format is not allowed. */
export function poNumberPreview(format, seq, date) {
  if (poFormatProblem(format)) return null;
  const two = (n) => String(n).padStart(2, "0");
  const parts = { YYYY: String(date.getFullYear()), YY: two(date.getFullYear() % 100), MM: two(date.getMonth() + 1),
    FY: financialYear(date) };
  return String(format).trim().replace(PO_TOKEN, (_, name, digits) =>
    parts[name] ?? String(seq).padStart(Number(digits), "0"));
}

/** "Imported 12 rows: 3 created, 1 updated, 8 unchanged." */
export function importSummary(result) {
  return `Imported ${result.rows} rows: ${result.created} created, ${result.updated} updated, ` +
    `${result.unchanged} unchanged.`;
}
