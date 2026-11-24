// Small helpers that turn backend data into what the screens show.

/** "Limit is Rs 5,000 [S1]." -> [{type:"text"}, {type:"marker", value:"S1"}, {type:"text"}] */
export function splitMarkers(text) {
  const source = text ?? "";
  const parts = [];
  const marker = /\[S(\d+)\]/g;
  let last = 0;
  let match;
  while ((match = marker.exec(source))) {
    if (match.index > last) parts.push({ type: "text", value: source.slice(last, match.index) });
    parts.push({ type: "marker", value: `S${match[1]}` });
    last = marker.lastIndex;
  }
  if (last < source.length) parts.push({ type: "text", value: source.slice(last) });
  return parts;
}

/** One citation as text: "Travel Policy (v2) · Hotels · page 4" */
export function citationText(citation) {
  let text = `${citation.title} (v${citation.version})`;
  if (citation.section_title) text += ` · ${citation.section_title}`;
  if (citation.page_number) text += ` · page ${citation.page_number}`;
  return text;
}

/** Colour of a status pill. */
export function statusTone(status) {
  if (status === "ANSWERED" || status === "HUMAN_REPLY") return "ok";
  if (status === "BLOCKED_INPUT" || status === "SERVICE_ERROR") return "bad";
  return "warn";
}

/** A stored message (GET /v1/conversations/{id}/messages) as an item of the chat screen. */
export function messageToItem(m) {
  if (m.role === "user") return { kind: "user", id: m.message_id, text: m.content };
  if (m.role === "human_agent") return { kind: "human", id: m.message_id, text: m.content };
  return {
    kind: "answer",
    id: m.message_id,
    message_id: m.message_id,
    answer: m.content,
    status: m.status,
    citations: m.citations || [],
    from_cache: m.from_cache,
    feedback: m.feedback,
    request_id: m.request_id,
    escalation: m.escalation,
    actions: m.actions || [],
  };
}

/** Reply buttons are shown only on the newest answer of the chat (an older step is no longer open). */
export function actionsFor(items, index) {
  const item = items[index];
  if (!item || item.kind !== "answer" || !item.actions?.length) return [];
  const newerAnswer = items.slice(index + 1).some((i) => i.kind === "answer" || i.kind === "user");
  return newerAnswer ? [] : item.actions;
}

/** True while a question is with finance support (then the chat reloads to fetch the reply). */
export function isWaitingForSupport(items) {
  return items.some((i) => i.escalation && ["open", "claimed"].includes(i.escalation.handoff_status));
}

export const HANDOFF_LABELS = {
  open: "Sent to finance support · waiting for an agent",
  claimed: "A finance support agent is working on it",
  resolved: "Answered by finance support (see below)",
  cancelled: "Request cancelled",
};

export const REASON_LABELS = {
  insufficient_evidence: "No answer in the documents",
  validation_failed: "Answer failed the checks",
  llm_unavailable: "AI model unavailable",
  knowledge_unavailable: "Documents unavailable",
  user_requested: "Employee asked for a person",
};

export function when(iso) {
  return iso ? new Date(iso).toLocaleString() : "–";
}
