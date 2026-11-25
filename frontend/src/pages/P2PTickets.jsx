import { useCallback, useEffect, useState } from "react";
import { call } from "../lib/api.js";
import { when } from "../lib/format.js";
import {
  TICKET_STATUSES, ageText, agentName, canCustomerNote, canReassign, rupees, statusLabel, ticketQuery, ticketTone,
} from "../lib/p2p.js";
import ErrorNote from "../components/ErrorNote.jsx";

const REFRESH_MS = 15000;

/** Finance agents (all P2P tickets) and procurement (PT tickets only): queue, ticket detail, work and customer
 *  notes, reassign (docs/P2P_DESIGN.md sections 5, 8, 12). P2P checks every role again. */
export default function P2PTickets({ user }) {
  const agent = canReassign(user.roles);
  const [filters, setFilters] = useState({ type: "", status: "", mine: false, includeClosed: false });
  const [tickets, setTickets] = useState(null);
  const [agents, setAgents] = useState([]);
  const [selected, setSelected] = useState(null);   // ticket number
  const [detail, setDetail] = useState(null);
  const [error, setError] = useState(null);

  const loadList = useCallback(async () => {
    try {
      setTickets((await call("p2p", ticketQuery(filters, user.roles))).tickets);
    } catch (err) {
      setError(err);
    }
  }, [filters, user.roles]);

  const loadDetail = useCallback(async (number) => {
    if (!number) return;
    try {
      setDetail(await call("p2p", `/tickets/${number}`));
    } catch (err) {
      setError(err);
    }
  }, []);

  useEffect(() => {
    loadList();
    const timer = setInterval(loadList, REFRESH_MS);
    return () => clearInterval(timer);
  }, [loadList]);

  useEffect(() => {
    if (!agent) return;
    call("p2p", "/tickets/agents").then((d) => setAgents(d.agents)).catch(() => setAgents([]));  // names only
  }, [agent]);

  function open(number) {
    setSelected(number);
    setDetail(null);
    setError(null);
    loadDetail(number);
  }

  async function changed() {
    await Promise.all([loadDetail(selected), loadList()]);
  }

  const set = (key) => (e) => setFilters({ ...filters, [key]: e.target.type === "checkbox" ? e.target.checked : e.target.value });

  return (
    <div className="page desk">
      <aside className="card">
        <h2>P2P tickets</h2>
        <div className="row tight">
          {agent && (
            <select value={filters.type} onChange={set("type")} aria-label="Ticket type">
              <option value="">All types</option>
              <option value="rt">RT (requests)</option>
              <option value="procurement">PT (procurement)</option>
            </select>
          )}
          <select value={filters.status} onChange={set("status")} aria-label="Status">
            <option value="">Any open status</option>
            {TICKET_STATUSES.map((s) => <option key={s} value={s}>{statusLabel(s)}</option>)}
          </select>
        </div>
        <div className="row tight small">
          {agent && <label className="row tight"><input type="checkbox" checked={filters.mine} onChange={set("mine")} /> Mine only</label>}
          <label className="row tight">
            <input type="checkbox" checked={filters.includeClosed} onChange={set("includeClosed")} /> Include closed
          </label>
        </div>
        <h3>Oldest first ({tickets?.length ?? 0})</h3>
        {tickets === null && !error && <p className="muted small">Loading…</p>}
        {tickets?.length === 0 && <p className="muted small">No tickets.</p>}
        {tickets?.map((t) => (
          <button key={t.ticket_number} className={`conv ${t.ticket_number === selected ? "on" : ""}`}
            onClick={() => open(t.ticket_number)}>
            <span><b className="mono">{t.ticket_number}</b> {t.item_name}</span>
            <small>
              {statusLabel(t.status)} · {ageText(t.age_hours)} · {agentName(t.assigned_agent_id, agents)}
            </small>
          </button>
        ))}
      </aside>

      <section>
        <ErrorNote error={error} />
        {!selected && <div className="empty">Pick a ticket to see its details and notes.</div>}
        {selected && !detail && !error && <div className="empty">Loading…</div>}
        {detail && (
          <>
            <Summary t={detail} agents={agents} />
            <Notes t={detail} />
            <NoteForm number={detail.ticket_number} customer={canCustomerNote(user.roles)} onSaved={changed} />
            {agent && detail.ticket_type === "rt" && detail.status !== "closed" && detail.status !== "cancelled" && (
              <Reassign t={detail} agents={agents} onSaved={changed} />
            )}
            <History t={detail} />
          </>
        )}
      </section>
    </div>
  );
}

function Summary({ t, agents }) {
  return (
    <div className="card">
      <div className="ticket-head">
        <h2 className="mono">{t.ticket_number}</h2>
        <span className={`pill ${ticketTone(t.status)}`}>{statusLabel(t.status)}</span>
      </div>
      <dl className="facts">
        <dt>Item</dt><dd>{t.quantity} {t.unit} · {t.item_name} <span className="mono small">{t.item_code}</span></dd>
        <dt>Project / task</dt><dd className="mono">{t.project_code ?? "–"} / {t.task_code ?? "–"}</dd>
        <dt>Estimate</dt><dd>{t.no_vendor ? "No vendor on record" : `${rupees(t.estimate_total)} (GST extra)`}</dd>
        <dt>Need by</dt><dd>{t.need_by} · deliver to {t.delivery_location}</dd>
        <dt>Assigned to</dt><dd>{agentName(t.assigned_agent_id, agents)}</dd>
        {t.next_due_reminder && <><dt>Next reminder</dt><dd>{when(t.next_due_reminder)}</dd></>}
        <dt>Raised</dt><dd>{when(t.created_at)} · age {ageText(t.age_hours)}{t.self_approval && " · self-approval"}</dd>
        {t.links?.length > 0 && (
          <>
            <dt>Linked</dt>
            <dd>{t.links.map((l) => <span key={l.ticket_number} className="pill mono">{l.ticket_number} ({l.link_type})</span>)}</dd>
          </>
        )}
      </dl>
    </div>
  );
}

function Notes({ t }) {
  return (
    <div className="card">
      <h4>Notes</h4>
      {(t.notes || []).length === 0 && <p className="muted">No notes yet.</p>}
      <ul className="notes">
        {(t.notes || []).map((n) => (
          <li key={n.id} className={n.note_type}>
            <span className={`pill ${n.note_type === "work" ? "warn" : "info"}`}>
              {n.note_type === "work" ? "Work note (internal)" : "Customer note"}
            </span>
            {n.body}
            <small>
              {n.author_type === "bot" ? "Bot" : "Agent"} · {when(n.created_at)}
              {n.email_status && ` · email ${n.email_status}`}
            </small>
          </li>
        ))}
      </ul>
    </div>
  );
}

function NoteForm({ number, customer, onSaved }) {
  const [type, setType] = useState("work");
  const [body, setBody] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [done, setDone] = useState(null);

  async function save(event) {
    event.preventDefault();
    if (!body.trim()) return;
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      await call("p2p", `/tickets/${number}/notes`, { method: "POST", json: { note_type: type, body: body.trim() } });
      setBody("");
      setDone(type === "customer" ? "Customer note added; it is emailed to the requester." : "Work note added.");
      await onSaved();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="card" onSubmit={save}>
      <h4>Add a note</h4>
      {customer && (
        <div className="row tight">
          <select value={type} onChange={(e) => setType(e.target.value)} aria-label="Note type">
            <option value="work">Work note (internal, finance only)</option>
            <option value="customer">Customer note (requester sees it, emailed)</option>
          </select>
        </div>
      )}
      <textarea rows={3} maxLength={4000} value={body} onChange={(e) => setBody(e.target.value)}
        placeholder={type === "customer" ? "Plain words for the requester" : "Internal note"} />
      <div className="row">
        <button disabled={busy || !body.trim()}>{busy ? "Saving…" : "Add note"}</button>
        {done && <span className="note">{done}</span>}
      </div>
      <ErrorNote error={error} />
    </form>
  );
}

function Reassign({ t, agents, onSaved }) {
  const [to, setTo] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [done, setDone] = useState(null);
  const choices = agents.filter((a) => a.user_id !== t.assigned_agent_id && a.user_id !== t.requester_id);

  async function save(event) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      const result = await call("p2p", `/tickets/${t.ticket_number}/reassign`, {
        method: "POST", json: { agent_user_id: to, reason: reason.trim() },
      });
      setDone(result.action === "reassigned" ? "Reassigned." : "No change.");
      setTo("");
      setReason("");
      await onSaved();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="card" onSubmit={save}>
      <h4>Reassign</h4>
      {choices.length === 0 && <p className="muted small">No other active finance agent with the P2P skill.</p>}
      {choices.length > 0 && (
        <>
          <select value={to} onChange={(e) => setTo(e.target.value)} aria-label="New agent">
            <option value="">— choose an agent —</option>
            {choices.map((a) => <option key={a.user_id} value={a.user_id}>{a.full_name} ({a.email})</option>)}
          </select>
          <input value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)}
            placeholder="Reason (required, saved in the audit trail)" />
          <div className="row">
            <button disabled={busy || !to || !reason.trim()}>{busy ? "Saving…" : "Reassign"}</button>
            {done && <span className="note">{done}</span>}
          </div>
        </>
      )}
      <ErrorNote error={error} />
    </form>
  );
}

function History({ t }) {
  if (!(t.status_history || []).length) return null;
  return (
    <div className="card">
      <h4>Status history</h4>
      <table>
        <tbody>
          {t.status_history.map((h, i) => (
            <tr key={i}>
              <td className="small">{when(h.created_at)}</td>
              <td className="small">{h.old_status ? statusLabel(h.old_status) : "–"} → <b>{statusLabel(h.new_status)}</b></td>
              <td className="small muted">{h.changed_by_type}{h.reason && ` · ${h.reason}`}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
