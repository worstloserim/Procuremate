// node --test: helpers of the Data admin page (P2P master data).
import { test } from "node:test";
import assert from "node:assert/strict";
import { ApiError } from "../src/lib/api.js";
import {
  agentLabel, csvRowErrors, duplicateOf, fieldErrors, financialYear, formBody, importSummary, inr, partnerLabel,
  poFormatProblem, poNumberPreview, statusAction, tabsFor,
} from "../src/lib/masterdata.js";

const ALL_TABS = ["projects", "items", "vendors", "vendor_items", "penalty_terms", "finance_agents", "company", "mailbox"];

test("procurement sees only the Vendors and Vendor-items tabs; data_admin sees all eight", () => {
  const ids = (roles) => tabsFor(roles).map((t) => t.id);
  assert.deepEqual(ids(["data_admin"]), ALL_TABS);
  assert.deepEqual(ids(["procurement"]), ["vendors", "vendor_items"]);
  assert.deepEqual(ids(["data_admin", "procurement"]), ALL_TABS);
  assert.deepEqual(ids(["employee", "partner"]), []);
  assert.deepEqual(ids(["finance_support_agent"]), []);
});

test("financial year is April to March", () => {
  assert.equal(financialYear(new Date(2026, 2, 31)), "2025-26");   // 31 March 2026
  assert.equal(financialYear(new Date(2026, 3, 1)), "2026-27");    // 1 April 2026
  assert.equal(financialYear(new Date(2027, 0, 15)), "2026-27");
  assert.equal(financialYear(new Date(2099, 3, 1)), "2099-00");
});

test("PO number preview, March and April", () => {
  assert.equal(poNumberPreview("PO/{FY}/{SEQ:5}", 1, new Date(2026, 2, 31)), "PO/2025-26/00001");
  assert.equal(poNumberPreview("PO/{FY}/{SEQ:5}", 1, new Date(2026, 3, 1)), "PO/2026-27/00001");
  assert.equal(poNumberPreview(" PO-{YYYY}{MM}-{SEQ:4} ", 42, new Date(2026, 10, 24)), "PO-202611-0042");
  assert.equal(poNumberPreview("{YY}{SEQ:3}", 1234, new Date(2026, 0, 1)), "261234");
  assert.equal(poNumberPreview("PO/{FY}", 1, new Date(2026, 3, 1)), null);
});

test("PO number format problems match the backend rules", () => {
  assert.equal(poFormatProblem("PO/{FY}/{SEQ:5}"), null);
  for (const bad of ["PO/{FY}", "PO/{SEQ}", "PO/{SEQ:0}", "PO/{SEQ:5}/{SEQ:5}", "PO/{DAY}/{SEQ:5}", "PO {SEQ:5}",
    "PO/{FY:2}/{SEQ:5}", `${"X".repeat(41)}{SEQ:5}`]) {
    assert.notEqual(poFormatProblem(bad), null, bad);
  }
  assert.match(poFormatProblem("PO/{DAY}/{SEQ:5}"), /unknown part \{DAY\}/);
});

test("finance agent toggle is away / active, and the label explains a missing name", () => {
  assert.deepEqual(statusAction("finance_agent", "active"), { status: "away", label: "Mark away" });
  assert.deepEqual(statusAction("finance_agent", "away"), { status: "active", label: "Mark active" });
  const id = "12345678-aaaa-bbbb";
  assert.equal(agentLabel({ user_id: id, full_name: "Anita", email: "anita@company.com", role_ok: true }),
    "Anita (anita@company.com)");
  assert.equal(agentLabel({ user_id: id, full_name: null, role_ok: false }),
    "12345678… — not an active finance agent in Identity");
  assert.equal(agentLabel({ user_id: id, full_name: null, role_ok: null }),
    "12345678… — name unavailable (Identity not reachable)");
});

const FIELDS = [
  { name: "vendor_code", createOnly: true },
  { name: "name" },
  { name: "gstin" },
  { name: "payment_terms_days" },
  { name: "rating", readOnly: true },
];

test("a create body leaves blank fields out, so the backend makes the vendor code", () => {
  assert.deepEqual(formBody(FIELDS, { vendor_code: " ", name: " Acme ", gstin: "", payment_terms_days: "30", rating: "4" }),
    { name: "Acme", payment_terms_days: "30" });
});

test("an edit body has only the changed fields, an emptied field is null, create-only fields are never sent", () => {
  const original = { vendor_code: "V0001", name: "Acme", gstin: "27ABCDE1234F1Z5", payment_terms_days: 30, rating: null };
  const values = { vendor_code: "V9999", name: "Acme", gstin: "", payment_terms_days: "45" };
  assert.deepEqual(formBody(FIELDS, values, original), { gstin: null, payment_terms_days: "45" });
  assert.deepEqual(formBody(FIELDS, { ...original, payment_terms_days: "30" }, original), {});
});

test("status toggle: close / reopen projects and tasks, inactive / active for the rest", () => {
  assert.deepEqual(statusAction("project", "active"), { status: "closed", label: "Close" });
  assert.deepEqual(statusAction("task", "closed"), { status: "active", label: "Reopen" });
  assert.deepEqual(statusAction("vendor", "active"), { status: "inactive", label: "Make inactive" });
  assert.deepEqual(statusAction("vendor_item", "inactive"), { status: "active", label: "Make active" });
});

test("a possible duplicate gives the existing vendor; other errors give null", () => {
  const dup = new ApiError(409, "Vendor V0003 (Acme) already exists.", "possible_duplicate", "r1",
    { details: { vendor_code: "V0003", name: "Acme", status: "inactive" } });
  assert.deepEqual(duplicateOf(dup), { vendor_code: "V0003", name: "Acme", status: "inactive" });
  assert.equal(duplicateOf(new ApiError(409, "GSTIN used", "gstin_taken", "r1", {})), null);
  assert.equal(duplicateOf(null), null);
});

test("CSV row errors and field errors are read from the error body", () => {
  const csv = new ApiError(422, "not imported", "csv_invalid", "r1",
    { errors: [{ row: 2, column: "gstin", message: "is not a valid GSTIN (15 characters)" }] });
  assert.deepEqual(csvRowErrors(csv), [{ row: 2, column: "gstin", message: "is not a valid GSTIN (15 characters)" }]);
  assert.deepEqual(csvRowErrors(new ApiError(403, "no", "forbidden")), []);
  const fields = new ApiError(422, "Some fields are not valid.", "invalid_fields", "r1",
    { details: { errors: [{ field: "name", message: "is required" }, { field: "", message: "bad" }] } });
  assert.deepEqual(fieldErrors(fields), ["name: is required", "bad"]);
  assert.deepEqual(fieldErrors(null), []);
});

test("project owner label, import summary and Indian money format", () => {
  const partners = [{ id: "u1", full_name: "Asha Rao", email: "asha@company.com" }];
  assert.equal(partnerLabel("u1", partners), "Asha Rao (asha@company.com)");
  assert.equal(partnerLabel("u2", partners), "not an active partner");
  assert.equal(partnerLabel("12345678-aaaa", null), "12345678…");
  assert.equal(importSummary({ rows: 12, created: 3, updated: 1, unchanged: 8 }),
    "Imported 12 rows: 3 created, 1 updated, 8 unchanged.");
  assert.equal(inr("120000.5"), "1,20,000.50");
  assert.equal(inr(null), "–");
});
