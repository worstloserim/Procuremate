// P5 pipeline monitor (demo only): layouts, event grouping and texts for pages/PipelineMonitor.jsx.
// Kept free of React and of the DOM, so node --test can test it.
//
// Events come from Chat's GET /api/chat/admin/pipeline/stream:
//   {type: "step", v, graph: "chat"|"rag"|"context", run_id, step, state: "running"|"done", ms, result, ts, detail}
// Nothing is stored on the server: the page keeps the latest MAX_RUNS runs in memory and can replay them.

export const MAX_RUNS = 3;
export const HOP_MS = 650;          // the dot's trip along one edge (at least ~500 ms, owner request)
export const MIN_DWELL_MS = 350;    // a node pulses at least this long, even when it took 1 ms
export const NODE_H = 38;
export const RECONNECT_MS = 3000;

export const TYPE_TAGS = {
  ai: { label: "AI model", bar: "#C2410C", bg: "#FFEDD5", fg: "#9A3412" },
  lc: { label: "AI + LangChain", bar: "#F59E0B", bg: "#FEF3C7", fg: "#92400E" },
  code: { label: "plain code or data", bar: "#CBC5BA", bg: "#F5F5F4", fg: "#57534E" },
};

// The mock's fixed positions for the chat graph (the node and edge LISTS come from get_graph()).
const CHAT_POSITIONS = {
  input_guard: [300, 30], classify: [300, 100], about_me: [66, 185], purchase: [186, 185], p2p_status: [306, 185],
  p2p_projects: [426, 185], contextualize: [586, 185], cache_lookup: [586, 255], cache_validate: [426, 325],
  retrieve: [586, 325], evidence_check: [586, 395], generate: [586, 465], output_validate: [586, 535],
  cache_store: [586, 605], respond: [300, 655],
};
const CHAT_NORMAL_ENDINGS = new Set(["purchase", "cache_validate"]);   // conditional edges to respond that are not stops

const DESCRIPTIONS = {
  chat: {
    input_guard: "Rules check the text for prompt injection, passwords and card numbers.",
    classify: "The light model labels the intent (JSON answer) and picks the branch.",
    contextualize: "Only for document questions: the light model rewrites a follow-up into a standalone question (also the cache key).",
    about_me: "Reads the user's own profile from Identity.",
    purchase: "P2P Request agent: the model (LangChain prompt + parser) reads item, quantity and date; code builds the estimate.",
    p2p_status: "Reads the user's purchase requests from P2P.",
    p2p_projects: "Lists the partner's projects and task codes from P2P.",
    cache_lookup: "Looks for a saved answer for this role group.",
    cache_validate: "Asks Knowledge whether the saved answer's sources are still current.",
    retrieve: "Calls Knowledge with the employee's own token (hybrid search). Open the RAG zoom view to see inside.",
    evidence_check: "The best similarity must reach the gate (0.60), or a finance agent is offered.",
    generate: "The heavy model writes the answer with [S#] citations.",
    output_validate: "Every answer needs a citation to a given source; every number must be in a cited source.",
    cache_store: "Saves the checked answer for this role group (removed after 7 days unused).",
    respond: "Sends the reply to the user.",
  },
  rag: {
    question: "The standalone question from contextualize (only its length is shown here).",
    embed_query: "Ollama nomic-embed-text turns the question into 768 numbers. Runs at the same time as the keyword search.",
    keyword_search: "PostgreSQL full-text search for exact words; the role filter is inside the SQL.",
    vector_search: "pgvector cosine distance finds chunks with a similar meaning; the role filter is inside the SQL.",
    rrf_fusion: "Reciprocal Rank Fusion: each list gives 1/(60 + rank); chunks found by both lists rise to the top.",
    evidence_check: "The best similarity must reach 0.60; otherwise no answer is written and a finance agent is offered.",
    answer_prompt: "Code puts the top sources and the rules into the answer prompt.",
    groq_generate: "The heavy model (Groq) writes the answer with [S#] citation markers.",
    output_validate: "Every answer needs a citation to a given source; every number must appear in a cited source.",
  },
  context: {
    ticket: "Context graph: the request (RT) is the centre; trace_links connect its decisions to vendors, items and projects.",
    vendor: "Linked vendors (trace_links, entity type vendor). The recommended vendor is named.",
    item: "Linked item code (entity type item).",
    project: "Linked project code (entity type project).",
    decisions: "Decision traces of this request family, by kind.",
    paid_orders: "Paid orders of the recommended vendor, and how many were on time.",
    mismatches_6m: "Failed three-way matches of the recommended vendor in the last 6 months.",
    vendor_history: "Context builder (builder.py), read only: the same numbers as the vendor rating.",
    facts_json: "Rule + quotes + vendor history as one small JSON (the facts block).",
    mask_and_cap: "Free text masked; the JSON kept under 2,800 characters (other quotes dropped if needed).",
    explain_prompt: "LangChain ChatPromptTemplate; the facts go in a separate <facts> block, marked as data.",
    light_model: "The light model writes 1 to 3 sentences through Chat's provider; it may not calculate new numbers.",
    output_parser: "PydanticOutputParser turns the reply into a typed object; one retry if it fails.",
    check_text: "Every number, date, % and code in the reply must be in the facts; otherwise the plain text is shown.",
    cached: "This recommendation was already explained: no model call.",
    save_once: "Saved on the recommendation, so the model runs once per recommendation.",
  },
};

const RAG_VIEW = {
  w: 136, h: 575,
  nodes: {
    question: [340, 30, "code"], embed_query: [200, 105, "ai"], keyword_search: [480, 105, "code"],
    vector_search: [200, 180, "code"], rrf_fusion: [340, 255, "code"], evidence_check: [340, 325, "code"],
    answer_prompt: [340, 395, "code"], groq_generate: [340, 465, "ai"], output_validate: [340, 535, "code"],
  },
  edges: [["question", "embed_query"], ["question", "keyword_search"], ["embed_query", "vector_search"],
    ["vector_search", "rrf_fusion"], ["keyword_search", "rrf_fusion"], ["rrf_fusion", "evidence_check"],
    ["evidence_check", "answer_prompt"], ["answer_prompt", "groq_generate"], ["groq_generate", "output_validate"]],
};

const CONTEXT_VIEW = {
  w: 132, h: 640,
  nodes: {
    ticket: [150, 330, "code"], vendor: [80, 110, "code"], item: [262, 250, "code"], project: [80, 450, "code"],
    decisions: [250, 450, "code"], paid_orders: [242, 60, "code"], mismatches_6m: [242, 160, "code"],
    vendor_history: [540, 110, "code"], facts_json: [540, 180, "code"], mask_and_cap: [540, 250, "code"],
    explain_prompt: [540, 320, "lc"], light_model: [540, 390, "ai"], output_parser: [540, 460, "lc"],
    check_text: [540, 530, "code"], cached: [300, 600, "code"], save_once: [540, 600, "code"],
  },
  edges: [["ticket", "vendor"], ["ticket", "item"], ["ticket", "project"], ["ticket", "decisions"],
    ["vendor", "paid_orders"], ["vendor", "mismatches_6m"], ["paid_orders", "vendor_history", 2],
    ["mismatches_6m", "vendor_history", 2], ["vendor_history", "facts_json"], ["decisions", "facts_json", 2],
    ["facts_json", "mask_and_cap"], ["mask_and_cap", "explain_prompt"], ["explain_prompt", "light_model"],
    ["light_model", "output_parser"], ["output_parser", "check_text"], ["check_text", "save_once"],
    ["ticket", "cached"], ["cached", "save_once", 2]],
};

export const VIEWS = [
  { id: "chat", label: "LangGraph", graph: "chat" },
  { id: "rag", label: "RAG zoom", graph: "rag" },
  { id: "context", label: "Context layer", graph: "context" },
];

function edgeList(raw) {
  return raw.map(([source, target, flag]) => ({ source, target, side: flag === 2, dashed: flag === 1 }));
}

/** The chat view from GET /admin/pipeline/graph: get_graph() nodes and edges on the mock's positions. */
export function chatLayout(shape) {
  const nodes = {};
  let spare = 0;
  for (const node of shape?.nodes ?? []) {
    const at = CHAT_POSITIONS[node.id] ?? [66 + (spare++ % 5) * 120, 715];   // a node the mock does not know
    nodes[node.id] = [at[0], at[1], TYPE_TAGS[node.type] ? node.type : "code"];
  }
  const edges = (shape?.edges ?? [])
    .filter((e) => nodes[e.source] && nodes[e.target])
    .map((e) => ({ source: e.source, target: e.target, side: false,
      dashed: Boolean(e.conditional) && e.target === "respond" && !CHAT_NORMAL_ENDINGS.has(e.source) }));
  return { id: "chat", w: 110, h: spare ? 735 : 690, nodes, edges, desc: DESCRIPTIONS.chat };
}

export function fixedLayout(id) {
  const view = id === "rag" ? RAG_VIEW : CONTEXT_VIEW;
  return { id, w: view.w, h: view.h, nodes: view.nodes, edges: edgeList(view.edges), desc: DESCRIPTIONS[id] };
}

export function edgeKey(a, b) {
  return `${a}->${b}`;
}

/** The SVG path of an edge (the mock's curves): side = S-curve from right edge to left edge, else a vertical
 *  curve when the target is lower than one node height, else a straight line. */
export function pathD(layout, a, b, side) {
  const [x1, y1] = layout.nodes[a];
  const [x2, y2] = layout.nodes[b];
  const H = NODE_H;
  if (side) {
    const s = x1 + layout.w / 2;
    const t = x2 - layout.w / 2;
    const m = (s + t) / 2;
    return `M${s} ${y1} C${m} ${y1} ${m} ${y2} ${t} ${y2}`;
  }
  if (y2 - y1 > H) {
    const s = y1 + H / 2;
    const t = y2 - H / 2;
    const m = (t - s) / 2;
    return `M${x1} ${s} C${x1} ${s + m} ${x2} ${t - m} ${x2} ${t}`;
  }
  return `M${x1} ${y1} L${x2} ${y2}`;
}

// ---------------------------------------------------------------- runs (latest MAX_RUNS, in memory only)

/** Add one stream event. Returns a NEW array of runs, newest first, at most MAX_RUNS. */
export function addEvent(runs, event) {
  if (!event?.run_id || !event.graph || !event.step) return runs;
  const found = runs.find((r) => r.id === event.run_id);
  const run = found
    ? { ...found, events: [...found.events, event] }
    : { id: event.run_id, firstTs: event.ts, events: [event] };
  run.primary = run.events.some((e) => e.graph === "context") ? "context" : "chat";
  run.finished = run.events.some((e) => e.step === "run_end");
  return (found ? runs.map((r) => (r.id === run.id ? run : r)) : [run, ...runs]).slice(0, MAX_RUNS);
}

/** The groups of one graph in arrival order: nodes whose "running" events came together run in parallel.
 *  A group is ready to play once the event after its running events has arrived (so parallel steps are complete).
 *  Each node: {step, ms, result, detail, done}. */
export function planGroups(events, graph) {
  const groups = [];
  const nodeOf = {};
  let open = null;
  const list = events.filter((e) => e.graph === graph && e.step !== "run_end");
  list.forEach((e) => {
    if (e.state === "running") {
      if (nodeOf[e.step]) return;
      const node = { step: e.step, done: false, ms: null, result: null, detail: {} };
      nodeOf[e.step] = node;
      if (open) open.nodes.push(node);
      else {
        open = { nodes: [node], ready: false };
        groups.push(open);
      }
      return;
    }
    if (e.state !== "done") return;
    if (open) {
      open.ready = true;
      open = null;
    }
    let node = nodeOf[e.step];
    if (!node) {                       // a step that sent only "done" (for example the cached path)
      node = { step: e.step, done: false, ms: null, result: null, detail: {} };
      nodeOf[e.step] = node;
      groups.push({ nodes: [node], ready: true });
    }
    Object.assign(node, { done: true, ms: e.ms ?? 0, result: e.result, detail: e.detail ?? {} });
  });
  const finished = events.some((e) => e.step === "run_end");
  if (open && finished) open.ready = true;
  return groups;
}

/** Edges the dot takes into `target`: from the latest done parent, plus every other done parent whose branch has
 *  not continued yet (a join like rrf_fusion gets one dot per branch). */
export function fromNodes(layout, doneOrder, target) {
  const parents = layout.edges.filter((e) => e.target === target).map((e) => e.source);
  const done = doneOrder.filter((s) => parents.includes(s));
  if (!done.length) return [];
  const latest = done[done.length - 1];
  const hasDoneChild = (s) => layout.edges.some((e) => e.source === s && e.target !== target && doneOrder.includes(e.target));
  return [...new Set([latest, ...done.filter((s) => s !== latest && !hasDoneChild(s))])];
}

/** Total (parallel groups count once, by their slowest node), visited, skipped, tokens. */
export function stats(groups, layout, finished) {
  let total = 0;
  let tokens = 0;
  const visited = new Set();
  for (const g of groups) {
    const done = g.nodes.filter((n) => n.done);
    if (!done.length) continue;
    total += Math.max(...done.map((n) => n.ms ?? 0));
    for (const n of done) {
      visited.add(n.step);
      tokens += nodeTokens(n.detail);
    }
  }
  const known = Object.keys(layout?.nodes ?? {});
  const skipped = finished ? known.filter((k) => !visited.has(k)).length : null;
  return { total, tokens, visited: visited.size, skipped };
}

export function nodeTokens(detail) {
  if (!detail) return 0;
  if (typeof detail.tokens === "number") return detail.tokens;
  if (typeof detail.input_tokens === "number" || typeof detail.output_tokens === "number") {
    return (detail.input_tokens ?? 0) + (detail.output_tokens ?? 0);
  }
  return 0;
}

/** Bar width (%) on a log scale, so a 1 ms and a 1,500 ms step both stay visible. */
export function logWidth(ms, max) {
  if (!max || max <= 0) return 2;
  return Math.max(2, Math.round((Math.log10((ms ?? 0) + 1) / Math.log10(max + 1)) * 100));
}

// ---------------------------------------------------------------- texts

function doneDetail(run, graph, step) {
  const e = [...(run?.events ?? [])].reverse().find((x) => x.graph === graph && x.step === step && x.state === "done");
  return e ? { result: e.result, detail: e.detail ?? {} } : null;
}

/** The short "Path" card text of a run. */
export function pathLabel(run) {
  if (!run) return "waiting";
  if (run.primary === "context") {
    const save = doneDetail(run, "context", "save_once");
    if (!save) return "Context layer → Explain";
    if (save.result === "cached") return "Explain: already saved (cached)";
    return save.detail.stored ? `Explain: saved (${save.detail.source ?? "ai"})` : "Explain: not saved";
  }
  const has = (step) => doneDetail(run, "chat", step);
  const end = has("respond")?.detail?.status;
  if (has("purchase")) return "Purchase (P2P)";
  if (has("p2p_status")) return "Ticket status (P2P)";
  if (has("p2p_projects")) return "My projects (P2P)";
  if (has("about_me")) return "About me";
  if (has("cache_validate")?.detail?.valid) return "Cache hit";
  if (end === "BLOCKED_INPUT") return "Blocked by the guard";
  if (["GREETING", "OUT_OF_SCOPE", "NEEDS_HUMAN"].includes(end)) return `Stopped at classify (${end.toLowerCase()})`;
  if (has("evidence_check")?.result === "NO_EVIDENCE") return "No evidence (below the gate)";
  if (has("output_validate")?.result === "NO_EVIDENCE") return "Answer stopped by output checks";
  if (has("generate")) return end === "ANSWERED" ? "RAG, cache miss" : "RAG, not answered";
  if (end === "SERVICE_ERROR") return "Service error";
  return run.finished ? (end ?? "Done") : "Running…";
}

/** The button text of a run. */
export function runLabel(run) {
  const time = run?.firstTs ? new Date(run.firstTs).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
  if (run?.primary === "context") {
    const code = doneDetail(run, "context", "ticket")?.detail?.code;
    return `${time} · Explain ${code ?? ""}`.trim();
  }
  return `${time} · ${pathLabel(run)}`;
}

/** The label inside a node: context nodes show the code they stand for. */
export function nodeLabel(view, step, detail) {
  if (view !== "context" || !detail) return step;
  if (detail.code) return detail.code;
  if (Array.isArray(detail.codes) && detail.codes.length) {
    return detail.codes.length > 1 ? `${detail.codes[0]} +${detail.codes.length - 1}` : detail.codes[0];
  }
  if (step === "decisions" && typeof detail.count === "number") return `decisions (${detail.count})`;
  return step;
}

const fmt = (n) => (typeof n === "number" ? n.toLocaleString("en-IN") : "—");

/** One line under a timeline row: what happened, from codes and counts only. */
export function infoText(graph, node) {
  const d = node.detail ?? {};
  const r = node.result;
  const stop = r && !["continue", "stored", "cached"].includes(r) ? ` · ${r}` : "";
  switch (node.step) {
    case "input_guard": return (d.passed ? "clean" : `blocked (${d.reason ?? "rule"})`);
    case "classify": return `${(d.intent ?? "?").replaceAll("_", " ")}${d.cacheable ? ", cacheable" : ""}${stop}`;
    case "contextualize": return d.rewritten ? "rewritten into a standalone question" : "kept as asked";
    case "cache_lookup": return `cache ${d.cache ?? "?"}`;
    case "cache_validate": return d.valid ? "sources still current" : "sources changed: answer again";
    case "retrieve": return `${fmt(d.chunks)} chunks via RRF${stop}`;
    case "evidence_check": return `best ${d.best ?? "?"} vs gate ${d.min ?? "?"}: ${d.pass ? "pass" : "below the gate"}`;
    case "generate": return d.model ? `${d.model} · ${fmt(d.input_tokens)} in / ${fmt(d.output_tokens)} out${stop}` : `no model answer${stop}`;
    case "output_validate": return (d.checks ?? []).every((c) => c.ok) ? "all checks pass" : `stopped${stop}`;
    case "cache_store": return d.stored ? "saved for this role group" : "not saved";
    case "respond": return `status ${d.status ?? "?"}`;
    case "question": return `${fmt(d.chars)} characters (text not shown)`;
    case "embed_query": return d.dim ? `${d.model ?? "embedding"} · ${d.dim} numbers` : `embedding failed${stop}`;
    case "keyword_search": return `${fmt(d.hits)} hits by exact words`;
    case "vector_search": return `top ${fmt(d.k)} by cosine`;
    case "rrf_fusion": return `${fmt(d.unique)} unique chunks fused, top ${fmt(d.rows?.length)} kept`;
    case "answer_prompt": return `${fmt(d.sources)} sources · ${fmt(d.prompt_chars)} characters`;
    case "groq_generate": return d.model ? `${d.model} · ${fmt(d.input_tokens)} in / ${fmt(d.output_tokens)} out${stop}` : `no model answer${stop}`;
    case "ticket": return `request ${d.code ?? ""}${d.codes?.length > 1 ? ` (+${d.codes.length - 1} linked tickets)` : ""}`;
    case "vendor": return `recommended ${d.code ?? "?"}; ${fmt(d.count)} linked vendor(s)`;
    case "item": return d.codes?.length ? `item ${d.codes.join(", ")}` : "no catalogue item linked";
    case "project": return d.codes?.length ? `project ${d.codes.join(", ")}` : "no project linked";
    case "decisions": return (d.kinds ?? []).map((k) => `${k.name} ×${k.count}`).join(", ") || "no decisions yet";
    case "paid_orders": return `${d.code}: ${fmt(d.paid_orders)} paid, ${fmt(d.on_time)} on time`;
    case "mismatches_6m": return `${d.code}: ${fmt(d.mismatches_6m)} failed matches`;
    case "vendor_history": return `history for ${fmt(d.vendors)} vendor(s)`;
    case "facts_json": return `${fmt(d.size)} of ${fmt(d.cap)} characters`;
    case "mask_and_cap": return `masked; ${fmt(d.size)} of ${fmt(d.cap)} characters${d.trimmed ? `, ${d.trimmed} quote(s) dropped` : ""}`;
    case "explain_prompt": return `facts as a <facts> block · ${fmt(d.prompt_chars)} prompt characters`;
    case "light_model": return d.model ? `${d.model} · ${fmt(d.input_tokens)} in / ${fmt(d.output_tokens)} out` : `no call${stop}`;
    case "output_parser": return d.result === "ok" ? `typed object: ok (try ${d.attempt})` : `bad JSON on try ${d.attempt}${stop}`;
    case "check_text": return d.result === "ok" ? "every number, date and code is in the facts: pass" : `plain text shown (${d.result})`;
    case "cached": return "explained before: no model call";
    case "save_once": return r === "cached" ? "already saved" : d.stored ? `saved (${d.source})` : `not saved (${d.reason ?? r})`;
    default: return r ?? "";
  }
}

/** The 0.60 gauge: fill and gate positions in %. */
export function gauge(detail) {
  const best = Math.min(1, Math.max(0, Number(detail?.best ?? 0)));
  const min = Math.min(1, Math.max(0, Number(detail?.min ?? 0.6)));
  return { fill: Math.round(best * 100), gate: Math.round(min * 100), best, min, pass: best >= min };
}

/** RRF table rows: "#1 (0.78)" / "—" and the score sum written out. */
export function rrfRows(detail) {
  const k = detail?.k_const ?? 60;
  return (detail?.rows ?? []).map((r) => {
    const parts = [r.vector_rank, r.keyword_rank].filter((n) => typeof n === "number").map((n) => `1/${k + n}`);
    return {
      chunk: r.section ? `${r.title}, ${r.section}` : r.title,
      vector: typeof r.vector_rank === "number" ? `#${r.vector_rank}${r.vector_cosine != null ? ` (${r.vector_cosine})` : ""}` : "—",
      keyword: typeof r.keyword_rank === "number" ? `#${r.keyword_rank}` : "—",
      score: `${parts.join(" + ") || "—"} = ${Number(r.rrf ?? 0).toFixed(4)}`,
    };
  });
}

export const CHECK_NAMES = {
  citation: "answer cites a source",
  known_source: "every cited [S#] was given",
  numbers_grounded: "every number is in a cited source",
};

/** Which run to show after the run list changed. Follow on: always the newest run. Follow off: keep the chosen run
 *  while it is still among the latest runs; once it dropped out, null (the page clears the graph, stats,
 *  "Now running" and the timeline). */
export function nextSelection(runs, selected, follow) {
  if (follow) return runs[0]?.id ?? null;
  return runs.some((r) => r.id === selected) ? selected : null;
}

/** The view to show when a new run arrives (follow live): context runs on the context view; a chat run keeps the
 *  RAG view if it is open (its RAG steps may still come). */
export function viewForRun(run, current) {
  if (!run) return current;
  if (run.primary === "context") return "context";
  return current === "context" ? "chat" : current;
}
