// node --test: the small pure helpers (stream parsing, menu by role, formatting).
import { test } from "node:test";
import assert from "node:assert/strict";
import { takeEvents } from "../src/lib/sse.js";
import { ALL_ROLES, screensFor, startScreen } from "../src/lib/roles.js";
import { citationText, isWaitingForSupport, messageToItem, splitMarkers, statusTone } from "../src/lib/format.js";

test("stream events are taken out whole; a half event waits for the next piece", () => {
  const first = takeEvents('data: {"type":"started"}\n\ndata: {"type":"delta","text":"Hot');
  assert.deepEqual(first.events, [{ type: "started" }]);
  const second = takeEvents(first.rest + 'el "}\n\n');
  assert.deepEqual(second.events, [{ type: "delta", text: "Hotel " }]);
  assert.equal(second.rest, "");
});

test("a broken stream event is skipped", () => {
  assert.deepEqual(takeEvents('data: {oops\n\ndata: {"type":"answer"}\n\n').events, [{ type: "answer" }]);
});

test("menu follows the roles", () => {
  const ids = (roles) => screensFor(roles).map((s) => s.id);
  assert.deepEqual(ids(["employee"]), ["chat", "myrequests", "account"]);
  // P1.6: the read-only Mail simulator for finance agents, data admin, finance admin and auditor
  // P5: the Pipeline monitor for finance agents, finance admins and data admins
  assert.deepEqual(ids(["finance_support_agent"]),
    ["chat", "myrequests", "desk", "p2ptickets", "pipeline", "mailsim", "account"]);
  assert.deepEqual(ids(["knowledge_admin"]), ["chat", "myrequests", "documents", "account"]);
  assert.deepEqual(ids(["finance_admin"]),
    ["chat", "myrequests", "users", "retention", "usage", "pipeline", "mailsim", "account"]);
  assert.deepEqual(ids(["auditor"]), ["chat", "myrequests", "retention", "audit", "mailsim", "account"]);
});

test("the P2P roles get their pages: Data admin for data_admin and procurement, My projects for partners", () => {
  for (const role of ["data_admin", "procurement", "partner"]) assert.ok(ALL_ROLES.includes(role));
  const ids = (roles) => screensFor(roles).map((s) => s.id);
  assert.deepEqual(ids(["data_admin"]),
    ["chat", "myrequests", "usage", "pipeline", "dataadmin", "mailsim", "account"]);   // P1.6, C0, P5
  // P2.2 (owner decision B3): procurement adds vendor replies on the Mail simulator page
  assert.deepEqual(ids(["procurement"]), ["chat", "myrequests", "p2ptickets", "dataadmin", "mailsim", "account"]);
  assert.deepEqual(ids(["employee", "partner"]), ["chat", "myrequests", "myprojects", "approvals", "account"]);
  assert.ok(!ids(["employee"]).includes("dataadmin") && !ids(["employee"]).includes("myprojects"));
});

test("U1 (owner Q5): every login choice starts on Home; the choice only adds a note", () => {
  assert.deepEqual(startScreen("finance_agent", ["finance_support_agent"]), { screen: "home", notice: null });
  assert.deepEqual(startScreen("auditor", ["auditor"]), { screen: "home", notice: null });
  assert.deepEqual(startScreen("data_admin", ["data_admin"]), { screen: "home", notice: null });
  assert.deepEqual(startScreen("procurement", ["procurement"]), { screen: "home", notice: null });
  assert.deepEqual(startScreen("user", ["employee"]), { screen: "home", notice: null });
});

test("an Admin choice without the role falls back to Home with a note", () => {
  const start = startScreen("procurement", ["employee"]);
  assert.equal(start.screen, "home");
  assert.match(start.notice, /don't have the Procurement role/);
});

test("citation markers are split out so they can be shown in bold", () => {
  assert.deepEqual(splitMarkers("Limit is Rs 5,000 [S1]. Metro [S2]"), [
    { type: "text", value: "Limit is Rs 5,000 " }, { type: "marker", value: "S1" },
    { type: "text", value: ". Metro " }, { type: "marker", value: "S2" },
  ]);
  assert.deepEqual(splitMarkers(null), []);
});

test("citation text and status colours", () => {
  assert.equal(citationText({ title: "Travel Policy", version: 2, section_title: "Hotels", page_number: 4 }),
    "Travel Policy (v2) · Hotels · page 4");
  assert.equal(citationText({ title: "Travel Policy", version: 1 }), "Travel Policy (v1)");
  assert.equal(statusTone("ANSWERED"), "ok");
  assert.equal(statusTone("BLOCKED_INPUT"), "bad");
  assert.equal(statusTone("NO_EVIDENCE"), "warn");
});

test("stored messages become chat items and a pending handoff is noticed", () => {
  const items = [
    { message_id: "1", role: "user", content: "Visa fee?" },
    { message_id: "2", role: "assistant", content: "I couldn't find…", status: "NO_EVIDENCE",
      escalation: { reason: "insufficient_evidence", handoff_status: "open" } },
  ].map(messageToItem);
  assert.equal(items[0].kind, "user");
  assert.equal(items[1].answer, "I couldn't find…");
  assert.equal(isWaitingForSupport(items), true);
  items[1].escalation.handoff_status = "resolved";
  assert.equal(isWaitingForSupport(items), false);
  assert.equal(messageToItem({ message_id: "3", role: "human_agent", content: "Paid in full." }).kind, "human");
});
