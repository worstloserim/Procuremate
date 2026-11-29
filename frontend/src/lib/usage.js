// C0: helpers for the Usage & cost page. Exact numbers from Chat's GET /admin/usage (llm_usage rows), which
// also carries Knowledge's own report (embeddings) in "knowledge". Nothing here estimates a number.
// Kept free of React and of window, so node --test can test it.

/** The query for a period. kind: today | month | range | all. today: "YYYY-MM-DD" (UTC, as the API). */
export function periodQuery(kind, today, from, to) {
  if (kind === "all") return "?all=true";
  if (kind === "month") return `?from=${today.slice(0, 8)}01&to=${today}`;
  if (kind === "range") return `?from=${from}&to=${to}`;
  return `?from=${today}&to=${today}`;
}

/** P2P's model steps run through Chat's provider (POST /internal/llm/json): shown as "P2P (via Chat): ...". */
export function stepLabel(step) {
  const s = String(step ?? "");
  if (s.startsWith("p2p_")) return `P2P (via Chat): ${s.slice(4).replaceAll("_", " ")}`;
  if (s === "purchase") return "P2P (via Chat): purchase request";
  return s.replaceAll("_", " ");
}

/** One totals row per service: chat, and knowledge when Knowledge answered. */
export function byService(report) {
  if (!report) return [];
  const rows = [{ service: "chat", ...report.totals }];
  if (report.knowledge && typeof report.knowledge === "object") {
    rows.push({ service: "knowledge", ...report.knowledge.totals });
  }
  return rows;
}

/** The sum of the service rows (chat + knowledge). */
export function grandTotals(report) {
  const sum = {};
  for (const row of byService(report)) {
    for (const [key, value] of Object.entries(row)) {
      if (typeof value === "number") sum[key] = (sum[key] ?? 0) + value;
    }
  }
  return sum;
}

export const COLUMNS = [
  ["calls", "Calls"], ["failed_calls", "Failures"], ["fallbacks", "Fallbacks"], ["prompt_tokens", "Input tokens"],
  ["completion_tokens", "Output tokens"], ["total_tokens", "Total tokens"], ["cached_prompt_tokens", "Cached input"],
  ["cost_inr", "Cost (INR)"], ["cache_hits", "Cache hits"], ["tokens_saved", "Tokens saved"],
  ["cost_saved_inr", "Saved (INR)"],
];

/** "12,34,567" for counts, "₹1,234.5678" for money (exact to 4 decimals; the API keeps 6). */
export function cell(key, value) {
  if (value === null || value === undefined) return "";
  if (key.endsWith("_inr")) {
    return `₹${Number(value).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
  }
  return typeof value === "number" ? value.toLocaleString("en-IN") : String(value);
}

/** Rows of one table: group = service | step | model | day. Knowledge rows are added for step, model and day. */
export function tableRows(report, group) {
  if (!report) return [];
  if (group === "service") return byService(report);
  const key = { step: "by_step", model: "by_model", day: "by_day" }[group];
  const tag = (service) => (row) => ({ service, ...row });
  const rows = (report[key] ?? []).map(tag("chat"));
  if (report.knowledge && typeof report.knowledge === "object") {
    rows.push(...(report.knowledge[key] ?? []).map(tag("knowledge")));
  }
  return rows;
}

function csvValue(value) {
  const text = value === null || value === undefined ? "" : String(value);
  return /[",\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

/** CSV with one section per table (raw numbers, no formatting), for the Export CSV button. */
export function toCsv(report) {
  if (!report) return "";
  const lines = [`Usage report,${csvValue(report.from)},${csvValue(report.to)},UTC`];
  const sections = [["service", ["service"]], ["step", ["service", "step"]],
                    ["model", ["service", "provider", "model"]], ["day", ["service", "day"]]];
  for (const [group, keys] of sections) {
    lines.push("", `By ${group}`, [...keys, ...COLUMNS.map(([k]) => k)].join(","));
    for (const row of tableRows(report, group)) {
      const label = keys.map((k) => csvValue(k === "step" ? stepLabel(row[k]) : row[k]));
      lines.push([...label, ...COLUMNS.map(([k]) => csvValue(row[k]))].join(","));
    }
  }
  return lines.join("\n") + "\n";
}

/** The red note for models without a price (their cost is empty, never a silent 0). */
export function priceNote(report) {
  const missing = report?.price_missing ?? [];
  if (!missing.length) return null;
  return `No price in LLM_PRICES_INR for ${missing.join(", ")}: the cost of these calls is not counted (shown empty, not 0).`;
}
