import { useCallback, useEffect, useState } from "react";
import { call } from "../lib/api.js";
import { when } from "../lib/format.js";
import { rupees, statusLabel, ticketTone } from "../lib/p2p.js";
import ErrorNote from "../components/ErrorNote.jsx";

/** Requester: my own RT tickets with their customer notes (docs/P2P_DESIGN.md sections 5 and 8).
 *  Work notes are internal and never come from P2P to this page. New requests start in the chat. */
export default function MyRequests() {
  const [tickets, setTickets] = useState(null);
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setTickets((await call("p2p", "/my/tickets")).tickets);
    } catch (err) {
      setError(err);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div className="page narrow">
      <div className="card">
        <div className="card-head">
          <h2>My requests</h2>
          <button className="ghost small" onClick={load}>Refresh</button>
        </div>
        <p className="muted small">
          Your purchase requests and their updates. To buy something, tell the assistant in “Ask finance”, for example
          “I need 2 laptops by next Friday”.
        </p>
        <ErrorNote error={error} />
        {tickets === null && !error && <p className="muted">Loading…</p>}
        {tickets?.length === 0 && <p className="empty">You have no purchase requests yet.</p>}
      </div>
      {tickets?.map((t) => (
        <div key={t.ticket_number} className="ticket">
          <div className="ticket-head">
            <b className="mono">{t.ticket_number}</b>
            <span className={`pill ${ticketTone(t.status)}`}>{statusLabel(t.status)}</span>
          </div>
          <div>{t.quantity} {t.unit} · <b>{t.item_name}</b> <span className="muted small mono">{t.item_code}</span></div>
          <div className="muted small">
            Project {t.project_code} / task {t.task_code} ·{" "}
            {t.estimate_total ? `estimate ${rupees(t.estimate_total)} (GST extra)` : "cost not estimated yet"} ·
            need by {t.need_by} · deliver to {t.delivery_location}
          </div>
          <div className="muted small">Raised {when(t.created_at)}</div>
          <ul className="notes">
            {(t.customer_notes || []).map((n, i) => (
              <li key={i}>{n.body}<small>{when(n.created_at)}</small></li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}
