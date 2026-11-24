import { useState } from "react";
import { call } from "../lib/api.js";
import { HANDOFF_LABELS, citationText, splitMarkers, statusTone } from "../lib/format.js";
import ErrorNote from "./ErrorNote.jsx";

/** One assistant answer: text with [S#] markers, status pills, feedback, escalation offer, sources. */
export default function Answer({ answer, actions = [], onAction, onEscalated }) {
  const [feedback, setFeedback] = useState(answer.feedback ?? null);

  async function rate(rating) {
    try {
      await call("chat", `/v1/messages/${answer.message_id}/feedback`, { method: "POST", json: { rating } });
      setFeedback(rating);
    } catch {
      /* feedback is optional; the answer stays */
    }
  }

  return (
    <div className="bubble answer">
      <div className="answer-text">
        {splitMarkers(answer.answer).map((part, i) =>
          part.type === "marker" ? <b key={i} className="marker">[{part.value}]</b> : <span key={i}>{part.value}</span>,
        )}
      </div>
      {answer.understood_as && <div className="understood">Understood as: “{answer.understood_as}”</div>}
      <div className="meta">
        <span className={`pill ${statusTone(answer.status)}`}>{answer.status}</span>
        {answer.from_cache && <span className="pill info">from cache</span>}
        {answer.used_memory && <span className="pill memory">used memory</span>}
        {answer.latency_ms != null && <span className="pill">{answer.latency_ms} ms</span>}
        {answer.request_id && (
          <span className="pill mono" title={`request id ${answer.request_id} (scripts\\trace.ps1)`}>
            {answer.request_id.slice(0, 8)}
          </span>
        )}
        {answer.message_id && (
          <span className="feedback">
            <button type="button" className={feedback === "up" ? "on" : ""} onClick={() => rate("up")} aria-label="Helpful">👍</button>
            <button type="button" className={feedback === "down" ? "on" : ""} onClick={() => rate("down")} aria-label="Not helpful">👎</button>
          </span>
        )}
      </div>
      {actions.length > 0 && onAction && (
        // Purchase request choices (P2P): a button just sends its reply as the next chat message.
        <div className="choices">
          {actions.map((a) => (
            <button key={a.reply} type="button" className="ghost small" onClick={() => onAction(a.reply)}>
              {a.label}
            </button>
          ))}
        </div>
      )}
      {answer.escalation && <Escalation offer={answer.escalation} onEscalated={onEscalated} />}
      {answer.citations?.length > 0 && (
        <ul className="cites">
          {answer.citations.map((c) => (
            <li key={c.marker}><b>[{c.marker}]</b> {citationText(c)}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Design 6.4: the bot offers, the employee confirms. Nothing goes to support without "yes". */
function Escalation({ offer, onEscalated }) {
  const [sent, setSent] = useState(null);
  const [declined, setDeclined] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState(null);
  const status = offer.handoff_status ?? sent;

  async function confirm() {
    setSending(true);
    setError(null);
    try {
      const result = await call("chat", `/v1/chat/${offer.request_id}/escalate`, { method: "POST" });
      setSent(result.status);
      onEscalated?.();
    } catch (err) {
      setError(err);
    } finally {
      setSending(false);
    }
  }

  if (status) {
    return <div className={`escalation ${status === "resolved" ? "done" : "sent"}`}>{HANDOFF_LABELS[status] ?? status}</div>;
  }
  if (declined) return <div className="escalation">OK. You can ask another question.</div>;
  if (offer.expires_at && new Date(offer.expires_at) < new Date()) {
    return <div className="escalation">This offer has expired. Ask the question again to get a new one.</div>;
  }
  return (
    <div className="escalation">
      <button type="button" className="small" disabled={sending} onClick={confirm}>
        {sending ? "Sending…" : "Yes, send to finance support"}
      </button>
      <button type="button" className="ghost small" onClick={() => setDeclined(true)}>No thanks</button>
      <ErrorNote error={error} />
    </div>
  );
}
