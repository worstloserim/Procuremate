import { useCallback, useEffect, useState } from "react";
import { call } from "../lib/api.js";
import { when } from "../lib/format.js";
import ErrorNote from "../components/ErrorNote.jsx";

/** Read-only inbox of the P2P mail simulator (MAIL_MODE=simulator; owner decision Q3, 25 Nov).
 *  Shows what P2P "sent", newest first. Nothing leaves the machine. */
export default function MailSimulator() {
  const [messages, setMessages] = useState(null);
  const [open, setOpen] = useState(null);
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setMessages((await call("p2p", "/mail/simulator/messages?limit=100")).messages);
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
          <h2>Mail simulator</h2>
          <button className="ghost small" onClick={load}>Refresh</button>
        </div>
        <p className="muted small">Emails P2P would send through Outlook. Read only; they are not really sent.</p>
        <ErrorNote error={error} />
        {messages === null && !error && <p className="muted">Loading…</p>}
        {messages?.length === 0 && <p className="empty">No emails yet.</p>}
      </div>
      {messages?.map((m) => (
        <div key={m.message_id} className="ticket">
          <button className="conv" onClick={() => setOpen(open === m.message_id ? null : m.message_id)}>
            <span><b>{m.subject}</b></span>
            <small>
              {m.kind} · to {m.to.join(", ") || "–"}{m.cc.length > 0 && ` · cc ${m.cc.join(", ")}`} · {when(m.created_at)}
            </small>
          </button>
          {open === m.message_id && (
            <pre className="small" style={{ whiteSpace: "pre-wrap" }}>
              From: {m.from ?? "(mailbox not set)"}{"\n"}Ticket: {m.ticket_number ?? "–"} · status {m.status}{"\n\n"}
              {m.body}
            </pre>
          )}
        </div>
      ))}
    </div>
  );
}
