// C0: Usage & cost page helpers.
import { test } from "node:test";
import assert from "node:assert/strict";
import { byService, grandTotals, periodQuery, priceNote, stepLabel, tableRows, toCsv } from "../src/lib/usage.js";
import { screensFor } from "../src/lib/roles.js";
import { parseHash } from "../src/lib/router.js";

const report = {
  from: "2026-11-01", to: "2026-11-29", price_missing: [],
  totals: { calls: 3, failed_calls: 1, fallbacks: 1, total_tokens: 100, cost_inr: 0.5, cost_saved_inr: 0.1 },
  by_step: [{ step: "p2p_quote_read", calls: 2, cost_inr: 0.4 }, { step: "generate", calls: 1, cost_inr: 0.1 }],
  by_model: [{ provider: "groq", model: "openai/gpt-oss-120b", calls: 3 }],
  by_day: [{ day: "2026-11-29", calls: 3 }],
  knowledge: { totals: { calls: 4, total_tokens: 40, cost_inr: 0 }, by_step: [{ step: "embed", calls: 4 }],
               by_model: [], by_day: [] },
};

test("periods map to the API query", () => {
  assert.equal(periodQuery("today", "2026-11-29"), "?from=2026-11-29&to=2026-11-29");
  assert.equal(periodQuery("month", "2026-11-29"), "?from=2026-11-01&to=2026-11-29");
  assert.equal(periodQuery("range", "2026-11-29", "2026-10-01", "2026-10-31"), "?from=2026-10-01&to=2026-10-31");
  assert.equal(periodQuery("all", "2026-11-29"), "?all=true");
});

test("P2P steps are shown as P2P (via Chat)", () => {
  assert.equal(stepLabel("p2p_quote_read"), "P2P (via Chat): quote read");
  assert.equal(stepLabel("classify"), "classify");
});

test("service rows and totals add Chat and Knowledge", () => {
  assert.deepEqual(byService(report).map((r) => r.service), ["chat", "knowledge"]);
  assert.equal(grandTotals(report).calls, 7);
  assert.equal(grandTotals({ ...report, knowledge: "unavailable" }).calls, 3);
  assert.deepEqual(tableRows(report, "step").map((r) => `${r.service}:${r.step}`),
                   ["chat:p2p_quote_read", "chat:generate", "knowledge:embed"]);
});

test("CSV has every table with raw numbers", () => {
  const csv = toCsv(report);
  assert.match(csv, /^Usage report,2026-11-01,2026-11-29,UTC/);
  assert.match(csv, /chat,P2P \(via Chat\): quote read,2,,/);
  assert.match(csv, /By day\nservice,day,calls/);
});

test("a model without a price gets a note, never a silent 0", () => {
  assert.equal(priceNote(report), null);
  assert.match(priceNote({ price_missing: ["openai/gpt-oss-120b"] }), /openai\/gpt-oss-120b/);
});

test("the page is for finance admins and data admins", () => {
  assert.ok(screensFor(["finance_admin"]).some((s) => s.id === "usage"));
  assert.ok(screensFor(["data_admin"]).some((s) => s.id === "usage"));
  assert.ok(!screensFor(["employee"]).some((s) => s.id === "usage"));
  assert.equal(parseHash("#/usage").screen, "usage");
});
