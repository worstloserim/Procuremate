import { useState } from "react";
import { DELIVERY_OUTCOMES, MAX_REASON, deliveryAnswerBody, deliveryAnswerProblem, todayIst } from "../lib/p2p.js";
import ActionButton from "./ActionButton.jsx";
import ErrorNote from "./ErrorNote.jsx";

/** Batch P3.1: the delivery answer (My requests for the requester; "Record confirmation" for the assigned agent,
 *  who also gives a reason). "Received and fine" needs only the date; Damaged, Wrong item and Short quantity need a
 *  short description (and the quantity received). P2P checks everything again.
 *  send(body) posts it; it throws on a P2P error (shown here, the typed values stay). */
export default function DeliveryAnswerForm({ ordered, unit, needsReason = false, send }) {
  const today = todayIst();
  const [answer, setAnswer] = useState({ outcome: "", received_date: today, quantity_received: "", description: "",
    reason: "" });
  const [error, setError] = useState(null);
  const problem = deliveryAnswerProblem(answer, { ordered, today, needsReason });
  const set = (key) => (e) => setAnswer({ ...answer, [key]: e.target.value });

  async function submit() {
    if (problem) return;
    setError(null);
    try {
      await send(deliveryAnswerBody(answer, { withReason: needsReason }));
    } catch (err) {
      setError(err);
    }
  }

  return (
    <div className="panel">
      <div className="row tight" role="radiogroup" aria-label="What happened">
        {DELIVERY_OUTCOMES.map((o) => (
          <button key={o.value} type="button" className={answer.outcome === o.value ? "" : "ghost"}
            aria-pressed={answer.outcome === o.value} onClick={() => setAnswer({ ...answer, outcome: o.value })}>
            {o.label}
          </button>
        ))}
      </div>
      {answer.outcome && (
        <div className="row tight">
          <label className="small">Received on{" "}
            <input type="date" value={answer.received_date} max={today} onChange={set("received_date")}
              aria-label="Received on" />
          </label>
          {answer.outcome === "short_quantity" && (
            <label className="small">Quantity received{" "}
              <input type="number" min="0" step="any" value={answer.quantity_received}
                onChange={set("quantity_received")} aria-label="Quantity received" style={{ width: "6em" }} />
              {ordered != null && <span className="muted"> of {ordered} {unit}</span>}
            </label>
          )}
        </div>
      )}
      {answer.outcome && answer.outcome !== "received_ok" && (
        <input value={answer.description} onChange={set("description")} maxLength={MAX_REASON}
          placeholder="What is wrong? (a few words)" aria-label="Description" />
      )}
      {answer.outcome && needsReason && (
        <input value={answer.reason} onChange={set("reason")} maxLength={MAX_REASON}
          placeholder="Reason, e.g. confirmed by phone" aria-label="Reason" />
      )}
      {answer.outcome && (
        <ActionButton disabled={Boolean(problem)} onClick={submit}>
          {needsReason ? "Record for the requester" : "Send my answer"}
        </ActionButton>
      )}
      {problem && answer.outcome && <p className="muted small">{problem}</p>}
      <ErrorNote error={error} />
    </div>
  );
}
