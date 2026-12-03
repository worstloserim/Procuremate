// P5: pipeline monitor helpers (layouts, grouping of live events, stats and texts). No backend needed.
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  HOP_MS, MAX_RUNS, addEvent, chatLayout, edgeCrossings, edgePath, fixedLayout, fromNodes, gauge, infoText, logWidth,
  nextSelection, nodeLabel, pathD, roundedPath,
  pathLabel, planGroups, rrfRows, runLabel, stats, viewForRun,
} from "../src/lib/pipeline.js";
import { navFor } from "../src/lib/nav.js";
import { hashFor, parseHash, resolveRoute } from "../src/lib/router.js";
import { screensFor } from "../src/lib/roles.js";

const ev = (graph, step, state, extra = {}) => ({ type: "step", graph, step, state, run_id: "r1",
  ts: "2026-12-02T10:00:00.000+00:00", ms: state === "done" ? 5 : null, result: "continue", detail: {}, ...extra });

const SHAPE = {
  nodes: ["input_guard", "classify", "contextualize", "cache_lookup", "cache_validate", "retrieve", "evidence_check",
    "generate", "output_validate", "cache_store", "respond", "about_me", "purchase", "p2p_status", "p2p_projects"]
    .map((id) => ({ id, type: ["classify", "contextualize", "retrieve", "generate"].includes(id) ? "ai"
      : id === "purchase" ? "lc" : "code" })),
  edges: [
    { source: "input_guard", target: "classify", conditional: true },
    { source: "input_guard", target: "respond", conditional: true },
    { source: "classify", target: "contextualize", conditional: true },
    { source: "classify", target: "respond", conditional: true },
    { source: "contextualize", target: "cache_lookup", conditional: false },
    { source: "cache_lookup", target: "retrieve", conditional: true },
    { source: "cache_lookup", target: "cache_validate", conditional: true },
    { source: "cache_validate", target: "respond", conditional: true },
    { source: "retrieve", target: "evidence_check", conditional: true },
    { source: "cache_store", target: "respond", conditional: false },
    { source: "purchase", target: "respond", conditional: true },
  ],
};

test("the chat view uses get_graph() nodes on the mock's fixed positions; early stops are dashed", () => {
  const layout = chatLayout(SHAPE);
  assert.deepEqual(layout.nodes.input_guard, [300, 30, "code"]);
  assert.deepEqual(layout.nodes.respond, [300, 655, "code"]);
  assert.equal(layout.nodes.classify[2], "ai");
  assert.equal(layout.nodes.purchase[2], "lc");
  const dashed = Object.fromEntries(layout.edges.map((e) => [`${e.source}>${e.target}`, e.dashed]));
  assert.equal(dashed["classify>respond"], true);
  assert.equal(dashed["input_guard>respond"], true);
  assert.equal(dashed["cache_validate>respond"], false);   // the normal cache-hit ending
  assert.equal(dashed["purchase>respond"], false);
  assert.equal(dashed["cache_store>respond"], false);
  const extra = chatLayout({ nodes: [...SHAPE.nodes, { id: "new_node", type: "weird" }], edges: [] });
  assert.equal(extra.nodes.new_node[2], "code");
  assert.ok(extra.h > layout.h);
});

test("the RAG and context views have the mock's nodes and the real step names", () => {
  const rag = fixedLayout("rag");
  assert.deepEqual(Object.keys(rag.nodes), ["question", "embed_query", "keyword_search", "vector_search", "rrf_fusion",
    "evidence_check", "answer_prompt", "groq_generate", "output_validate"]);
  assert.equal(rag.nodes.answer_prompt[2], "code");          // a plain f-string in graph.py, not LangChain
  const ctx = fixedLayout("context");
  assert.equal(ctx.nodes.explain_prompt[2], "lc");
  assert.equal(ctx.nodes.light_model[2], "ai");
  assert.ok(ctx.edges.some((e) => e.source === "ticket" && e.target === "cached"));
  assert.ok(ctx.edges.find((e) => e.source === "paid_orders").side);
});

test("edges are the mock's curves", () => {
  const rag = fixedLayout("rag");
  assert.equal(pathD(rag, "question", "embed_query", false), "M340 49 C340 67.5 200 67.5 200 86");
  assert.match(pathD(fixedLayout("context"), "paid_orders", "vendor_history", true), /^M308 60 C/);
  assert.equal(pathD({ w: 100, nodes: { a: [0, 10], b: [50, 20] } }, "a", "b", false), "M0 10 L50 20");
});

test("parallel steps form one group; a group is ready once the next event arrived", () => {
  const events = [
    ev("rag", "question", "running"), ev("rag", "question", "done"),
    ev("rag", "embed_query", "running"), ev("rag", "keyword_search", "running"),
  ];
  let groups = planGroups(events, "rag");
  assert.equal(groups.length, 2);
  assert.deepEqual(groups[1].nodes.map((n) => n.step), ["embed_query", "keyword_search"]);
  assert.equal(groups[1].ready, false);                        // the second parallel step could still come
  events.push(ev("rag", "keyword_search", "done", { ms: 14, detail: { hits: 4 } }));
  groups = planGroups(events, "rag");
  assert.equal(groups[1].ready, true);
  assert.equal(groups[1].nodes[1].done, true);
  assert.equal(groups[1].nodes[0].done, false);                // the player waits for embed_query's "done"
  assert.deepEqual(planGroups(events, "chat"), []);            // other graphs are ignored
});

test("a step with only 'done' (the cached path) is its own group; run_end closes an open group", () => {
  const groups = planGroups([ev("context", "ticket", "running"), ev("context", "ticket", "done"),
    ev("context", "save_once", "done", { result: "cached" }), ev("context", "run_end", "done")], "context");
  assert.deepEqual(groups.map((g) => g.nodes.map((n) => n.step)), [["ticket"], ["save_once"]]);
  const open = planGroups([ev("chat", "respond", "running"), ev("chat", "run_end", "done")], "chat");
  assert.equal(open[0].ready, true);
});

test("dots come from the latest done parent, and one per open branch at a join", () => {
  const rag = fixedLayout("rag");
  assert.deepEqual(fromNodes(rag, ["question", "keyword_search", "embed_query", "vector_search"], "rrf_fusion"),
    ["vector_search", "keyword_search"]);
  const chat = chatLayout(SHAPE);
  // respond after the cache-hit path: from cache_validate only (classify and input_guard went on)
  assert.deepEqual(fromNodes(chat, ["input_guard", "classify", "contextualize", "cache_lookup", "cache_validate"],
    "respond"), ["cache_validate"]);
  assert.deepEqual(fromNodes(chat, [], "input_guard"), []);
});

test("runs: newest first, at most 3, events appended in order", () => {
  let runs = [];
  for (const id of ["a", "b", "c", "d"]) {
    runs = addEvent(runs, ev("chat", "input_guard", "running", { run_id: id }));
  }
  assert.equal(runs.length, MAX_RUNS);
  assert.deepEqual(runs.map((r) => r.id), ["d", "c", "b"]);
  runs = addEvent(runs, ev("chat", "run_end", "done", { run_id: "c" }));
  assert.deepEqual(runs.map((r) => r.id), ["d", "c", "b"]);
  assert.equal(runs[1].finished, true);
  assert.equal(runs[1].events.length, 2);
  runs = addEvent(runs, ev("context", "ticket", "running", { run_id: "e" }));
  assert.equal(runs[0].primary, "context");
  assert.equal(addEvent(runs, { type: "step" }), runs);         // a broken event changes nothing
});

test("stats: parallel steps count once, tokens are exact numbers, skipped only when finished", () => {
  const rag = fixedLayout("rag");
  const groups = planGroups([
    ev("rag", "question", "running"), ev("rag", "question", "done", { ms: 1 }),
    ev("rag", "embed_query", "running"), ev("rag", "keyword_search", "running"),
    ev("rag", "keyword_search", "done", { ms: 14 }), ev("rag", "embed_query", "done", { ms: 45 }),
    ev("rag", "groq_generate", "running"),
    ev("rag", "groq_generate", "done", { ms: 1450, detail: { input_tokens: 1000, output_tokens: 320 } }),
  ], "rag");
  assert.deepEqual(stats(groups, rag, false), { total: 1496, tokens: 1320, visited: 4, skipped: null });
  assert.equal(stats(groups, rag, true).skipped, 5);
});

test("log-scale bars keep small steps visible", () => {
  assert.equal(logWidth(1450, 1450), 100);
  assert.ok(logWidth(1, 1450) >= 2 && logWidth(1, 1450) < 20);
  assert.equal(logWidth(0, 0), 2);
});

test("path labels from the steps that ran", () => {
  const run = (events) => addEvent([], events[0]).concat([]).map((r) => ({ ...r, events, finished: true }))[0];
  const chat = (step, detail = {}, result = "continue") => ev("chat", step, "done", { detail, result });
  assert.equal(pathLabel(run([chat("cache_validate", { valid: true }), chat("respond", { status: "ANSWERED" })])),
    "Cache hit");
  assert.equal(pathLabel(run([chat("generate"), chat("respond", { status: "ANSWERED" })])), "RAG, cache miss");
  assert.equal(pathLabel(run([chat("classify"), chat("respond", { status: "OUT_OF_SCOPE" })])),
    "Stopped at classify (out_of_scope)");
  assert.equal(pathLabel(run([chat("purchase"), chat("respond", { status: "ANSWERED" })])), "Purchase (P2P)");
  assert.equal(pathLabel(run([chat("evidence_check", {}, "NO_EVIDENCE")])), "No evidence (below the gate)");
  const ctx = { ...run([ev("context", "ticket", "done", { detail: { code: "RT0000123" } }),
    ev("context", "save_once", "done", { result: "cached", detail: { cached: true } })]), primary: "context" };
  assert.equal(pathLabel(ctx), "Explain: already saved (cached)");
  assert.match(runLabel(ctx), /Explain RT0000123$/);
  assert.equal(pathLabel(null), "waiting");
});

test("context nodes show their codes; other views show the step name", () => {
  assert.equal(nodeLabel("context", "vendor", { code: "V0083", codes: ["V0083", "V0082"] }), "V0083");
  assert.equal(nodeLabel("context", "item", { codes: ["ITM-42"] }), "ITM-42");
  assert.equal(nodeLabel("context", "project", { codes: ["PRJ-1", "PRJ-2"] }), "PRJ-1 +1");
  assert.equal(nodeLabel("context", "decisions", { count: 3, kinds: [] }), "decisions (3)");
  assert.equal(nodeLabel("rag", "rrf_fusion", { rows: [] }), "rrf_fusion");
});

test("timeline texts use codes and counts only", () => {
  assert.equal(infoText("rag", { step: "keyword_search", detail: { hits: 4 }, result: "continue" }),
    "4 hits by exact words");
  assert.equal(infoText("rag", { step: "evidence_check", detail: { best: 0.78, min: 0.6, pass: true } }),
    "best 0.78 vs gate 0.6: pass");
  assert.equal(infoText("context", { step: "mask_and_cap", detail: { size: 1840, cap: 2800, trimmed: 1 } }),
    "masked; 1,840 of 2,800 characters, 1 quote(s) dropped");
  assert.equal(infoText("context", { step: "check_text", detail: { result: "number_not_in_facts" } }),
    "plain text shown (number_not_in_facts)");
  assert.equal(infoText("chat", { step: "classify", detail: { intent: "finance_question", cacheable: true },
    result: "continue" }), "finance question, cacheable");
});

test("RRF table and the 0.60 gauge", () => {
  assert.deepEqual(rrfRows({ k_const: 60, rows: [
    { title: "Travel policy", section: "4 Daily allowance", vector_rank: 1, vector_cosine: 0.78, keyword_rank: 1, rrf: 0.032787 },
    { title: "Document (no access)", section: null, vector_rank: null, keyword_rank: 2, rrf: 0.016129 },
  ] }), [
    { chunk: "Travel policy, 4 Daily allowance", vector: "#1 (0.78)", keyword: "#1", score: "1/61 + 1/61 = 0.0328" },
    { chunk: "Document (no access)", vector: "—", keyword: "#2", score: "1/62 = 0.0161" },
  ]);
  assert.deepEqual(gauge({ best: 0.78, min: 0.6 }), { fill: 78, gate: 60, best: 0.78, min: 0.6, pass: true });
  assert.equal(gauge({ best: 0.4, min: 0.6 }).pass, false);
});

test("follow live: context runs open the context view; chat runs keep the RAG view", () => {
  assert.equal(viewForRun({ primary: "context" }, "chat"), "context");
  assert.equal(viewForRun({ primary: "chat" }, "rag"), "rag");
  assert.equal(viewForRun({ primary: "chat" }, "context"), "chat");
  assert.ok(HOP_MS >= 500);
});

test("a run that drops out of the latest 3: follow picks the newest, otherwise nothing stays on screen", () => {
  let runs = [];
  for (const id of ["a", "b", "c"]) runs = addEvent(runs, ev("chat", "input_guard", "running", { run_id: id }));
  assert.equal(nextSelection(runs, "a", false), "a");                  // still in the list: kept
  runs = addEvent(runs, ev("chat", "input_guard", "running", { run_id: "d" }));   // "a" drops out
  assert.equal(nextSelection(runs, "a", true), "d");                   // follow on: the newest run
  assert.equal(nextSelection(runs, "a", false), null);                 // follow off: cleared
  assert.equal(nextSelection([], null, true), null);
});

test("follow on keeps playing new runs; follow off keeps the chosen run", () => {
  let runs = addEvent([], ev("chat", "input_guard", "running", { run_id: "a" }));
  assert.equal(nextSelection(runs, null, true), "a");
  runs = addEvent(runs, ev("context", "ticket", "running", { run_id: "b" }));
  assert.equal(nextSelection(runs, "a", true), "b");                   // a new run plays by itself
  assert.equal(nextSelection(runs, "a", false), "a");                  // after a run click (follow off)
});

test("the page: only a run click turns follow off, and follow starts on", async () => {
  const { readFileSync } = await import("node:fs");
  const page = readFileSync(new URL("../src/pages/PipelineMonitor.jsx", import.meta.url), "utf8");
  assert.match(page, /useState\(true\);\s*\n\s*const \[canSeeFacts/);  // follow is on after every page load
  const views = page.slice(page.indexOf('className="pm-seg"'), page.indexOf('className="pm-runs"'));
  assert.ok(!views.includes("setFollow"));                             // view buttons keep following
  const runs = page.slice(page.indexOf('className="pm-runs"'), page.indexOf('className="pm-stats"'));
  assert.ok(runs.includes("setFollow(false)"));
});

// The real edges of services/chat/app/pipeline/graph.py _build() (START and END left out, as the API does)
const REAL_CHAT = {
  nodes: ["input_guard", "classify", "contextualize", "about_me", "purchase", "p2p_status", "p2p_projects",
    "cache_lookup", "cache_validate", "retrieve", "evidence_check", "generate", "output_validate", "cache_store",
    "respond"].map((id) => ({ id, type: "code" })),
  edges: [
    ["input_guard", "purchase", true], ["input_guard", "classify", true], ["input_guard", "respond", true],
    ["classify", "about_me", true], ["classify", "purchase", true], ["classify", "p2p_status", true],
    ["classify", "p2p_projects", true], ["classify", "contextualize", true], ["classify", "respond", true],
    ["contextualize", "cache_lookup", false], ["about_me", "respond", false], ["purchase", "classify", true],
    ["purchase", "contextualize", true],      // owner decision 2 Dec: a new request that is not a purchase
    ["purchase", "respond", true], ["p2p_status", "respond", false], ["p2p_projects", "respond", false],
    ["cache_lookup", "cache_validate", true], ["cache_lookup", "retrieve", true],
    ["cache_validate", "retrieve", true], ["cache_validate", "respond", true],
    ["retrieve", "evidence_check", true], ["retrieve", "respond", true],
    ["evidence_check", "generate", true], ["evidence_check", "respond", true],
    ["generate", "output_validate", true], ["generate", "respond", true],
    ["output_validate", "cache_store", false], ["cache_store", "respond", false],
  ].map(([source, target, conditional]) => ({ source, target, conditional })),
};

const unrouted = (layout) => ({ ...layout, edges: layout.edges.map(({ route, d, ...e }) => e) });

test("the old straight stop edges went through p2p_status (the bug this check catches)", () => {
  const crossings = edgeCrossings(unrouted(chatLayout(REAL_CHAT)));
  assert.ok(crossings.some((c) => c.source === "classify" && c.target === "respond" && c.node === "p2p_status"));
  assert.ok(crossings.some((c) => c.source === "input_guard" && c.target === "respond"));
});

test("no edge of the chat, RAG or context view crosses a node that is not its source or target", () => {
  for (const layout of [chatLayout(REAL_CHAT), fixedLayout("rag"), fixedLayout("context")]) {
    assert.deepEqual(edgeCrossings(layout), [], layout.id);
  }
});

test("the stop edges are routed around the branch row on their own lanes; clear edges keep the mock's curve", () => {
  const layout = chatLayout(REAL_CHAT);
  const edge = (a, b) => layout.edges.find((e) => e.source === a && e.target === b);
  const stops = [edge("classify", "respond"), edge("input_guard", "respond")];
  for (const e of stops) {
    assert.ok(e.route && e.d.startsWith("M") && e.d.includes("Q"), `${e.source} routed`);
    assert.equal(e.dashed, true);                                       // still drawn as a stop edge
  }
  const lanes = stops.map((e) => e.route[2][0]);
  assert.notEqual(lanes[0], lanes[1]);                                 // never drawn on top of each other
  const exit = edge("purchase", "contextualize");                     // straight across it would hit 2 nodes
  assert.ok(exit && (exit.route || edgeCrossings({ ...layout, edges: [exit] }).length === 0));
  const plain = edge("contextualize", "cache_lookup");
  assert.equal(plain.route, undefined);
  assert.equal(edgePath(layout, plain), pathD(layout, "contextualize", "cache_lookup", false));
});

test("rounded paths: straight runs stay straight, corners become small curves", () => {
  assert.equal(roundedPath([[0, 0], [0, 50], [40, 50]]), "M0 0 L0 44 Q0 50 6 50 L40 50");
  assert.equal(roundedPath([[0, 0], [0, 10], [0, 20]]), "M0 0 L0 20");
});

test("the page is for finance admins, data admins and finance agents only, in the Admin section", () => {
  for (const role of ["finance_admin", "data_admin", "finance_support_agent"]) {
    assert.ok(screensFor([role]).some((s) => s.id === "pipeline"), role);
    const admin = navFor([role]).find((s) => s.id === "admin");
    assert.ok(admin.items.some((i) => i.id === "pipeline" && i.label === "Pipeline monitor"), role);
  }
  for (const role of ["employee", "auditor", "knowledge_admin", "procurement", "partner"]) {
    assert.ok(!screensFor([role]).some((s) => s.id === "pipeline"), role);
    assert.equal(resolveRoute(parseHash("#/pipeline"), [role]).screen, "home");
  }
  assert.equal(hashFor("pipeline"), "#/pipeline");
  assert.equal(parseHash("#/pipeline").screen, "pipeline");
});
