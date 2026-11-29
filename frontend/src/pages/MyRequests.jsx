import { useCallback, useEffect, useState } from "react";
import { call } from "../lib/api.js";
import { when } from "../lib/format.js";
import { canCancelSourcing, canConfirmCost, canConfirmDelivery, matchStateText, poDate, requesterCostText, rupees,
  statusLabel, ticketTone } from "../lib/p2p.js";
import ErrorNote from "../components/ErrorNote.jsx";
import ActionButton from "../components/ActionButton.jsx";
import DeliveryAnswerForm from "../components/DeliveryAnswerForm.jsx";
import TicketSearch from "../components/TicketSearch.jsx";
import { PRODUCT } from "../lib/nav.js";
import { hashFor } from "../lib/router.js";
import { SEARCH_DOWN_TEXT, notFoundText } from "../lib/search.js";

/** Requester: my own RT tickets with their customer notes (docs/P2P_DESIGN.md sections 5 and 8).
 *  Work notes are internal and never come from P2P to this page. New requests start in the chat. */
export default function MyRequests({ ticket = null, go }) {
  const [tickets, setTickets] = useState(null);
  const [error, setError] = useState(null);

  // U1: #/my-requests/RT… shows that one ticket (P2P searches only the requester's own tickets)
  const load = useCallback(async () => {
    setError(null);
    try {
      const path = ticket ? `/my/tickets?number=${encodeURIComponent(ticket)}` : "/my/tickets";
      setTickets((await call("p2p", path)).tickets);
    } catch (err) {
      setError(err);
    }
  }, [ticket]);

  useEffect(() => {
    setTickets(null);
    load();
  }, [load]);

  async function find(number) {
    try {
      const found = (await call("p2p", `/my/tickets?number=${encodeURIComponent(number)}`)).tickets;
      if (!found.length) return notFoundText(number);
      go("myrequests", found[0].ticket_number);
      return null;
    } catch {
      return SEARCH_DOWN_TEXT;
    }
  }

  return (
    <div className="page narrow">
      <div className="card">
        <div className="card-head">
          <h2>{ticket ? `Request ${ticket}` : "My requests"}</h2>
          <button className="ghost small" onClick={load}>Refresh</button>
        </div>
        <p className="muted small">
          Your purchase requests and their updates. To buy something, tell{" "}
          <a href={hashFor("chat")}>{PRODUCT}</a>, for example “I need 2 laptops by next Friday”.
        </p>
        <TicketSearch onFind={find} label="Find one of my requests" />
        {ticket && <p className="small"><a href={hashFor("myrequests")}>Show all my requests</a></p>}
        <ErrorNote error={error} />
        {tickets === null && !error && <p className="muted">Loading…</p>}
        {tickets?.length === 0 && (
          <p className="empty">{ticket ? notFoundText(ticket) : "You have no purchase requests yet."}</p>
        )}
      </div>
      {tickets?.map((t) => (
        <div key={t.ticket_number} className={`ticket ${t.ticket_number === ticket ? "focus" : ""}`}>
          <div className="ticket-head">
            <b className="mono">{t.ticket_number}</b>
            <span className={`pill ${ticketTone(t.status)}`}>{statusLabel(t.status)}</span>
          </div>
          <div>{t.quantity} {t.unit} · <b>{t.item_name}</b> <span className="muted small mono">{t.item_code}</span></div>
          {t.specification && <div className="muted small">Specification: {t.specification}</div>}
          <div className="muted small">
            Project {t.project_code} / task {t.task_code} ·{" "}
            {t.source === "non_catalogue"
              ? requesterCostText(t)
              : (t.estimate_total ? `estimate ${rupees(t.estimate_total)} (GST extra)` : "cost not estimated yet")} ·
            {t.source === "non_catalogue" ? ` wanted by ${t.need_by}` : ` need by ${t.need_by}`} · deliver to{" "}
            {t.delivery_location}
          </div>
          <div className="muted small">Raised {when(t.created_at)}</div>
          {(canConfirmCost(t) || canCancelSourcing(t)) && <CostActions t={t} onDone={load} />}
          {t.delivery?.match_state && (
            <div className="small"><b>{matchStateText(t.delivery.match_state)}</b></div>
          )}
          {canConfirmDelivery(t) && <DeliveryActions t={t} onDone={load} />}
          {t.delivery?.answer && (
            <div className="small">Your delivery answer: <b>{t.delivery.answer_text}</b>
              {t.delivery.received_date && ` (received on ${poDate(t.delivery.received_date)})`}
              {t.delivery.recorded_by_type === "agent" && " · recorded by the finance agent on your behalf"}
            </div>
          )}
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

/** P3.1: the vendor says the item is delivered: the requester answers (only their own ticket; P2P checks it). */
function DeliveryActions({ t, onDone }) {
  async function send(body) {
    await call("p2p", `/my/tickets/${t.ticket_number}/delivery`, { method: "POST", json: body });
    await onDone();
  }
  return (
    <div>
      <p className="small"><b>{(t.delivery.round ?? 1) > 1
        ? "The replacement or the rest of your order is delivered. What have you received now?"
        : "The vendor has confirmed delivery. Did you receive the item?"}</b></p>
      <DeliveryAnswerForm ordered={t.delivery.quantity_ordered} unit={t.delivery.unit} send={send} />
    </div>
  );
}

/** P1.7: after procurement found a vendor, the requester sends the cost for partner approval, or cancels
 *  (cancelling is also possible while procurement is still sourcing). P2P checks everything again. */
function CostActions({ t, onDone }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  async function act(path, question) {
    if (question && !window.confirm(question)) return;
    setBusy(true);
    setError(null);
    try {
      await call("p2p", `/my/tickets/${t.ticket_number}/${path}`, { method: "POST" });
      await onDone();
    } catch (err) {
      setError(err);
      await onDone();                       // e.g. a budget hold adds a note
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <div className="row">
        {canConfirmCost(t) && (
          <ActionButton disabled={busy} onClick={() => act("confirm-cost")}>Send for approval</ActionButton>
        )}
        {canCancelSourcing(t) && (
          <ActionButton className="ghost" disabled={busy}
            onClick={() => act("cancel", `Cancel ${t.ticket_number}? Procurement will be told.`)}>
            Cancel request
          </ActionButton>
        )}
      </div>
      <ErrorNote error={error} />
    </div>
  );
}
