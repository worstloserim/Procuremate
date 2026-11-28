import { useState } from "react";
import { searchProblem, ticketNumber } from "../lib/search.js";
import Icon from "./Icon.jsx";

/** U1: "Find a ticket" box. onFind(number) returns a promise of a message to show ("No ticket … that you can
 *  open.") or null when it opened the ticket. The same box is used in the top bar and above the ticket lists. */
export default function TicketSearch({ onFind, label = "Find a ticket", compact = false }) {
  const [text, setText] = useState("");
  const [message, setMessage] = useState(null);
  const [busy, setBusy] = useState(false);

  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    const problem = searchProblem(text);
    if (problem) {
      setMessage(problem);
      return;
    }
    setBusy(true);
    setMessage(null);
    try {
      const answer = await onFind(ticketNumber(text));
      setMessage(answer ?? null);
      if (!answer) setText("");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form role="search" className={`ticket-search ${compact ? "compact" : ""}`} onSubmit={submit}>
      <div className="search-box">
        <Icon name="search" size={16} />
        <input value={text} onChange={(e) => setText(e.target.value)}
          placeholder="Ticket number, e.g. RT0002534" aria-label={label} autoComplete="off" spellCheck="false" />
        <button type="submit" className="small" disabled={busy} aria-busy={busy || undefined}>
          {busy ? "Working..." : "Open"}
        </button>
      </div>
      {message && <p className="search-message small" role="status">{message}</p>}
    </form>
  );
}
