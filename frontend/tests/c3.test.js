// C3: PO versions helpers (Amend PO form, versions list, downloads).
import { test } from "node:test";
import assert from "node:assert/strict";
import { amendBody, amendProblem, canAmendPo, poPdfPath, poVersionFileName, versionChangeText } from "../src/lib/p2p.js";

const po = { deliver_by: "2026-12-06", quantity: "2.000", delivery_address: "HQ: 1 MG Road", can_amend: true };

test("only changed fields are sent, with the reason", () => {
  assert.equal(amendBody({ ...po, quantity: 2, reason: "x" }, po), null);
  assert.deepEqual(amendBody({ ...po, quantity: "1", reason: " vendor short " }, po), { quantity: "1", reason: "vendor short" });
  assert.deepEqual(amendBody({ deliver_by: "2026-12-10", quantity: 2, delivery_address: "Plant 2", reason: "r" }, po),
                   { deliver_by: "2026-12-10", delivery_address: "Plant 2", reason: "r" });
});

test("the form explains what is wrong", () => {
  assert.match(amendProblem({ ...po, quantity: "3", reason: "r" }, po), /only go down/);
  assert.match(amendProblem({ ...po, quantity: "0", reason: "r" }, po), /only go down/);
  assert.match(amendProblem({ ...po, quantity: 2, reason: "r" }, po), /Change Deliver by/);
  assert.match(amendProblem({ ...po, quantity: "1", reason: "" }, po), /reason/);
  assert.equal(amendProblem({ ...po, quantity: "1", reason: "r" }, po), null);
});

test("only the assigned agent sees Amend PO, and only when P2P allows it", () => {
  const t = { assigned_agent_id: "a1", po };
  assert.equal(canAmendPo(t, "a1"), true);
  assert.equal(canAmendPo(t, "a2"), false);
  assert.equal(canAmendPo({ ...t, po: { ...po, can_amend: false } }, "a1"), false);
});

test("versions download by revision with their own file names", () => {
  assert.equal(poPdfPath("RT0000001"), "/tickets/RT0000001/po/pdf");
  assert.equal(poPdfPath("RT0000001", 0), "/tickets/RT0000001/po/pdf?revision=0");
  assert.equal(poVersionFileName("PO/2026-27/00001", 0), "PO-2026-27-00001.pdf");
  assert.equal(poVersionFileName("PO/2026-27/00001", 2), "PO-2026-27-00001-Rev2.pdf");
  assert.equal(versionChangeText([]), "original");
  assert.equal(versionChangeText([{ field: "deliver_by", old: "2026-12-06", new: "2026-12-10" },
                                  { field: "quantity", old: "2.000", new: "1" }, { field: "delivery_address" }]),
               "Deliver by 6 Dec 2026 -> 10 Dec 2026; quantity 2 -> 1; delivery address changed");
});
