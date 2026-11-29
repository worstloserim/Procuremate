// C2: Audit trail page helpers (auditor only, read only).
import { test } from "node:test";
import assert from "node:assert/strict";
import { auditCsvPath, auditFilterProblem, auditPath, eventLabel, eventSummary } from "../src/lib/audit.js";
import { screensFor } from "../src/lib/roles.js";
import { navFor } from "../src/lib/nav.js";
import { parseHash } from "../src/lib/router.js";

test("filled filters become the query; empty ones are left out", () => {
  assert.equal(auditPath({ ticket: " rt12 ", vendor: "", project: "PRJ-101" }),
               "/audit/events?ticket=rt12&project=PRJ-101&limit=100");
  assert.equal(auditPath({ po: "PO/2026-27/00001" }, { beforeId: 55 }),
               "/audit/events?po=PO%2F2026-27%2F00001&before_id=55&limit=100");
  assert.equal(auditCsvPath({}), "/audit/events.csv");
  assert.equal(auditCsvPath({ vendor: "V0001" }), "/audit/events.csv?vendor=V0001");
});

test("the person filter takes a user id; dates must be in order", () => {
  assert.match(auditFilterProblem({ person: "Ravi" }), /user id/);
  assert.equal(auditFilterProblem({ person: "3f2a1b4c-0000-4000-8000-000000000001" }), null);
  assert.match(auditFilterProblem({ date_from: "2026-11-29", date_to: "2026-11-01" }), /before/);
});

test("one readable line per event, names for known user ids", () => {
  const id = "3f2a1b4c-0000-4000-8000-000000000001";
  const e = { event_type: "p2p.quote_finalised", payload: { ticket_number: "RT1", by: id, vendor_code: "V1",
    nested: { a: 1 } } };
  assert.equal(eventSummary(e, { [id]: "Asha Rao" }), "by: Asha Rao · vendor code: V1");
  assert.equal(eventSummary(e), "by: 3f2a1b4c… · vendor code: V1");
  assert.equal(eventLabel("p2p.quote_finalised"), "quote finalised");
});

test("only the auditor sees the Audit trail", () => {
  assert.ok(screensFor(["auditor"]).some((s) => s.id === "audit"));
  for (const role of ["finance_admin", "data_admin", "finance_support_agent", "procurement", "employee"]) {
    assert.ok(!screensFor([role]).some((s) => s.id === "audit"), role);
  }
  assert.ok(navFor(["auditor"]).some((s) => s.items.some((i) => i.id === "audit")));
  assert.equal(parseHash("#/audit").screen, "audit");
});
