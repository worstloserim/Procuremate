import { useCallback, useEffect, useState } from "react";
import { call } from "../lib/api.js";
import { REASON_LABELS } from "../lib/format.js";
import ErrorNote from "../components/ErrorNote.jsx";
import ActionButton from "../components/ActionButton.jsx";

const REFRESH_MS = 8000;

/** Finance support agent: shared queue, claim the oldest, reply (design section 7). */
export default function SupportDesk() {
  const [queue, setQueue] = useState({ count: 0, items: [] });
  const [mine, setMine] = useState([]);
  const [selectedId, setSelectedId] = useState(null);
  const [reply, setReply] = useState("");
  const [note, setNote] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [q, m] = await Promise.all([call("support", "/handoffs/queue"), call("support", "/handoffs/mine")]);
      setQueue(q);
      setMine(m.items);
    } catch (err) {
      setError(err);
    }
  }, []);

  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, REFRESH_MS);
    return () => clearInterval(timer);
  }, [refresh]);

  const selected = mine.find((h) => h.handoff_id === selectedId) ?? null;
  const claimLost = selectedId && !selected && !busy;

  async function claimNext() {
    setBusy(true);
    setNote(null);
    setError(null);
    try {
      const handoff = await call("support", "/handoffs/claim", { method: "POST" });
      if (!handoff) {
        setNote("The queue is empty.");
      } else {
        await refresh();
        setSelectedId(handoff.handoff_id);
        setReply("");
      }
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  async function act(what) {
    if (what === "reply" && !reply.trim()) {
      setNote("Write a reply first.");
      return;
    }
    setBusy(true);
    setNote(null);
    setError(null);
    try {
      await call("support", `/handoffs/${selectedId}/${what}`, {
        method: "POST", json: what === "reply" ? { text: reply.trim() } : undefined,
      });
      if (what !== "renew") {
        setSelectedId(null);
        setReply("");
        setNote(what === "reply" ? "Reply sent. The employee sees it in their chat." : "Returned to the queue.");
      }
      await refresh();
    } catch (err) {
      setError(err);
      await refresh();
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page desk">
      <aside className="card">
        <ActionButton className="wide" disabled={busy} onClick={claimNext}>Take next request</ActionButton>
        <h3>My requests</h3>
        {mine.length === 0 && <p className="muted small">Nothing claimed.</p>}
        {mine.map((h) => (
          <button key={h.handoff_id} className={`conv ${h.handoff_id === selectedId ? "on" : ""}`}
            onClick={() => { setSelectedId(h.handoff_id); setNote(null); }}>
            <span>{h.question.slice(0, 90)}</span>
            <small>lease until {new Date(h.claim_expires_at).toLocaleTimeString()}</small>
          </button>
        ))}
        <h3>Queue, oldest first ({queue.count})</h3>
        {queue.items.length === 0 && <p className="muted small">Queue is empty.</p>}
        {queue.items.map((h) => (
          <div key={h.handoff_id} className="queue-item">
            {h.question}
            <small>{REASON_LABELS[h.reason] ?? h.reason} · waiting {h.waiting_minutes} min</small>
          </div>
        ))}
      </aside>

      <section>
        <ErrorNote error={error} />
        {note && <div className="note">{note}</div>}
        {claimLost && <div className="note">Your claim on that request ended (released or expired). It is back in the queue.</div>}
        {!selected && !note && !claimLost && <div className="empty">Take a request from the queue to start.</div>}
        {selected && (
          <>
            <div className="card">
              <h4>Question</h4>
              <span className="pill warn">{REASON_LABELS[selected.reason] ?? selected.reason}</span>{" "}
              <span className="muted small">
                waiting {selected.waiting_minutes} min · lease until {new Date(selected.claim_expires_at).toLocaleTimeString()}
              </span>
              <p className="big-text">{selected.question}</p>
            </div>
            <div className="card">
              <h4>Chat summary</h4>
              <p>{selected.chat_summary || "No summary yet (short chat)."}</p>
            </div>
            <div className="card">
              <h4>Last messages</h4>
              {(selected.recent_messages || []).length === 0 && <p className="muted">None.</p>}
              {(selected.recent_messages || []).map((m, i) => (
                <div key={i} className="recent"><b>{m.role}</b> {m.content}</div>
              ))}
            </div>
            <div className="card">
              <h4>Your reply to the employee</h4>
              <textarea rows={5} maxLength={4000} value={reply} onChange={(e) => setReply(e.target.value)}
                placeholder="Write the answer. It appears in the employee's chat." />
              <div className="row">
                <ActionButton disabled={busy} onClick={() => act("reply")}>Send reply</ActionButton>
                <ActionButton className="ghost" disabled={busy} onClick={() => act("renew")}>Keep (renew 15 min)</ActionButton>
                <ActionButton className="ghost" disabled={busy} onClick={() => act("release")}>Return to queue</ActionButton>
              </div>
            </div>
          </>
        )}
      </section>
    </div>
  );
}
