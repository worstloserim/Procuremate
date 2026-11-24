// node --test: helpers of the Data admin page (P2P master data).
import { test } from "node:test";
import assert from "node:assert/strict";
import { ApiError } from "../src/lib/api.js";
import {
  csvRowErrors, duplicateOf, fieldErrors, formBody, importSummary, inr, partnerLabel, statusAction, tabsFor,
} from "../src/lib/masterdata.js";

test("procurement sees only the Vendors and Vendor-items tabs; data_admin sees all four", () => {
  const ids = (roles) => tabsFor(roles).map((t) => t.id);
  assert.deepEqual(ids(["data_admin"]), ["projects", "items", "vendors", "vendor_items"]);
  assert.deepEqual(ids(["procurement"]), ["vendors", "vendor_items"]);
  assert.deepEqual(ids(["data_admin", "procurement"]), ["projects", "items", "vendors", "vendor_items"]);
  assert.deepEqual(ids(["employee", "partner"]), []);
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
