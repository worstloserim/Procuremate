import { useCallback, useEffect, useState } from "react";
import { call } from "../lib/api.js";
import { when } from "../lib/format.js";
import {
  MAX_REASON, SOURCING_ACTIONS, TICKET_STATUSES, ageText, agentName, canCustomerNote, canEditQuote, canFinalise,
  canReassign, canRetryPo, canSource, penaltyText, poDate, poFileName, amendBody, amendProblem, canAmendPo, explanationLabel, poPdfPath, poVersionFileName, versionChangeText, poStateLabel, poTone,
  canRequestQuote, canSetDeliveryDate, changeText, deliveryDateLabel, deliveryDateProblem, deliveryDateTone,
  defaultNoteType, finaliseProblem, isAssignedAgent, noteHint, quoteCheckLabel, replyFlagLines, sourcingSummary,
  VENDOR_FOUND_BUTTON, VENDOR_FOUND_DONE,
  canEditInvoice, canMarkReviewed, canRecordDelivery, confirmationText, invoiceChecksOk, invoiceFileName,
  invoiceFlagLines, invoiceLineCheck, invoicePdfPath, invoiceStatusLabel, invoiceTone, noteAuthor, outcomeLabel,
  selectionLabel, selectionTone, quoteCheckTone, quoteFlagText, quoteSourceLabel,
  quoteStatusLabel, quoteTone, quoteValueText, rejectReasonProblem, rfqHeader, rfqStatusLabel, rfqTone, rupees,
  shouldReload, showFewerVendors, statusLabel, ticketQuery, ticketTone, vendorFoundProblem, waitProblem, waitsForPo,
  TICKET_TYPES, exceptionKindLabel, exceptionPath, exceptionStatusText, isPreviousRound, matchValue,
  matchWaitingText, reasonProblem, todayIst, exceptionDifferences, linkLabel, splitInvoices,
  PAYMENTS_DUE, adjustmentLabel, adjustmentProblem, amountDiffers, payableLines, paymentDueText, paymentProblem,
  paymentStateLabel, paymentTone, ratingText, canReassignTicket, reassignHint, prefilledAmount,
  decisionLines, lastPaidText, mismatchWarning, vendorHistoryText,
} from "../lib/p2p.js";
import { moneyValue } from "../lib/money.js";
import ErrorNote from "../components/ErrorNote.jsx";
import ActionButton from "../components/ActionButton.jsx";
import DeliveryAnswerForm from "../components/DeliveryAnswerForm.jsx";
import TicketSearch from "../components/TicketSearch.jsx";
import { SEARCH_DOWN_TEXT, notFoundText } from "../lib/search.js";

const REFRESH_MS = 15000;

/** Finance agents (all P2P tickets) and procurement (PT tickets only): queue, ticket detail, work and customer
 *  notes, reassign (docs/P2P_DESIGN.md sections 5, 8, 12). P2P checks every role again. */
export default function P2PTickets({ user, ticket = null, go }) {
  const agent = canReassign(user.roles);
  const [filters, setFilters] = useState({ type: "", status: "", mine: false, includeClosed: false, sourcing: false });
  const [tickets, setTickets] = useState(null);
  const [agents, setAgents] = useState([]);
  const selected = ticket;                          // U1: the open ticket is in the URL (#/p2p-tickets/RT…)
  const [detail, setDetail] = useState(null);
  const [error, setError] = useState(null);
  const [hidden, setHidden] = useState(false);       // 403/404: "No ticket … that you can open."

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
      setDetail(await call("p2p", `/tickets/${encodeURIComponent(number)}`));
      setHidden(false);
    } catch (err) {
      if (err?.status === 404 || err?.status === 403) {   // the same words for "not found" and "not yours"
        setDetail(null);
        setHidden(true);
      } else {
        setError(err);
      }
    }
  }, []);

  useEffect(() => {
    setDetail(null);
    setError(null);
    setHidden(false);
    loadDetail(selected);
  }, [selected, loadDetail]);

  async function find(number) {
    try {
      await call("p2p", `/tickets/${encodeURIComponent(number)}`);
      go("p2ptickets", number);
      return null;
    } catch (err) {
      return err?.status === 404 || err?.status === 403 ? notFoundText(number) : SEARCH_DOWN_TEXT;
    }
  }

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
    go("p2ptickets", number);                        // the effect above loads it; Back returns to the last one
  }

  async function changed() {
    setError(null);
    await Promise.all([loadDetail(selected), loadList()]);
  }

  /** P2.3a: an action answered 409/404 (the screen was old): load the ticket again and show the reason on top
   *  (a box keyed by the recommendation may remount, so its own error line would be lost). */
  async function stale(err) {
    await Promise.all([loadDetail(selected), loadList()]);
    setError(err);
  }

  /** Each form's catch: an old screen reloads, other errors stay next to the form (typed values kept). */
  const failed = (setLocal) => async (err) => {
    if (shouldReload(err)) await stale(err);
    else setLocal(err);
  };

  const set = (key) => (e) => setFilters({ ...filters, [key]: e.target.type === "checkbox" ? e.target.checked : e.target.value });

  return (
    <div className="page desk">
      <aside className="card">
        <h2>P2P tickets</h2>
        <TicketSearch onFind={find} label="Find a P2P ticket" />
        <div className="row tight">
          {agent && (
            <select value={filters.type} onChange={set("type")} aria-label="Ticket type">
              {TICKET_TYPES.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
          )}
          <select value={filters.status} onChange={set("status")} aria-label="Status">
            <option value="">Any open status</option>
            {TICKET_STATUSES.map((s) => <option key={s} value={s}>{statusLabel(s, "staff")}</option>)}
          </select>
        </div>
        <div className="row tight small">
          {agent && <label className="row tight"><input type="checkbox" checked={filters.mine} onChange={set("mine")} /> Mine only</label>}
          <label className="row tight">
            <input type="checkbox" checked={filters.sourcing} onChange={set("sourcing")} /> Sourcing only
          </label>
          <label className="row tight">
            <input type="checkbox" checked={filters.includeClosed} onChange={set("includeClosed")} /> Include closed
          </label>
        </div>
        <h3>{filters.type === PAYMENTS_DUE ? "Soonest due first" : "Oldest first"} ({tickets?.length ?? 0})</h3>
        {tickets === null && !error && <p className="muted small">Loading…</p>}
        {tickets?.length === 0 && <p className="muted small">No tickets.</p>}
        {tickets?.map((t) => (
          <button key={t.ticket_number} className={`conv ${t.ticket_number === selected ? "on" : ""}`}
            aria-current={t.ticket_number === selected ? "true" : undefined}
            onClick={() => open(t.ticket_number)}>
            <span><b className="mono">{t.ticket_number}</b> {t.item_name}</span>
            <small>
              {t.payment_state ? paymentDueText(t) : `${statusLabel(t.status, "staff")} · ${ageText(t.age_hours)}`}
              {" · "}{agentName(t.assigned_agent_id, agents, t.assigned_agent_name)}
            </small>
          </button>
        ))}
      </aside>

      <section>
        <ErrorNote error={error} />
        {!selected && <div className="empty">Pick a ticket to see its details and notes.</div>}
        {selected && hidden && <div className="empty">{notFoundText(selected)}</div>}
        {selected && !detail && !error && !hidden && <div className="empty">Loading…</div>}
        {detail && (
          <>
            <Summary t={detail} agents={agents} />
            {canSource(user.roles, detail) && <SourcingPanel t={detail} onSaved={changed} failed={failed} />}
            {agent && detail.rfq && (
              <SelectionBox key={detail.rfq.selection?.recommended_quote_id ?? "none"} t={detail} userId={user.id}
                agents={agents} onSaved={changed} failed={failed} />
            )}
            {agent && detail.fresh_rfq && (detail.fresh_rfq.can_stop || detail.fresh_rfq.awaiting_extension) && (
              <FreshRfqPanel t={detail} userId={user.id} onSaved={changed} failed={failed} />
            )}
            {agent && detail.exception && <ExceptionPanel t={detail} onSaved={changed} failed={failed} />}
            {agent && detail.finance && <FinancePanel t={detail} onSaved={changed} failed={failed} />}
            {agent && detail.match && <MatchPanel t={detail} />}
            {agent && detail.delivery && (
              <DeliveryPanel t={detail} userId={user.id} onSaved={changed} failed={failed} />
            )}
            {agent && detail.po && <PoPanel t={detail} userId={user.id} onSaved={changed} failed={failed} />}
            {agent && (detail.rfq || waitsForPo(detail)) && (
              <RfqPanel t={detail} userId={user.id} onSaved={changed} failed={failed} />
            )}
            <Notes t={detail} />
            <NoteForm key={detail.ticket_number} number={detail.ticket_number}
              customer={canCustomerNote(user.roles, detail)} initialType={defaultNoteType(user.roles, detail)}
              hint={noteHint(user.roles, detail)} onSaved={changed} failed={failed} />
            {agent && canReassignTicket(detail) && (
              <Reassign t={detail} agents={agents} onSaved={changed} failed={failed} />
            )}
            {agent && detail.decisions && <DecisionHistory t={detail} />}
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
        <span className={`pill ${ticketTone(t.status)}`}>{statusLabel(t.status, "staff")}</span>
      </div>
      <dl className="facts">
        <dt>Item</dt>
        <dd>
          {t.quantity} {t.unit} · {t.item_name} <span className="mono small">{t.item_code}</span>
          {t.source === "non_catalogue" && <span className="pill info">Not in the catalogue</span>}
        </dd>
        {t.specification && <><dt>Specification</dt><dd>{t.specification}</dd></>}
        <dt>Project / task</dt><dd className="mono">{t.project_code ?? "–"} / {t.task_code ?? "–"}</dd>
        {t.source === "non_catalogue" ? (
          <>
            <dt>Sourcing</dt>
            <dd>{sourcingSummary(t.sourcing, when)}</dd>
          </>
        ) : (
          <><dt>Estimate</dt><dd>{t.no_vendor ? "No vendor on record" : `${rupees(t.estimate_total)} (GST extra)`}
            {lastPaidText(t.context?.last_paid) && <div className="muted small">{lastPaidText(t.context.last_paid)}</div>}
          </dd></>
        )}
        <dt>Need by</dt><dd>{t.need_by} · deliver to {t.delivery_location}</dd>
        <dt>Assigned to</dt><dd>{agentName(t.assigned_agent_id, agents, t.assigned_agent_name)}</dd>
        {t.next_due_reminder && <><dt>Next reminder</dt><dd>{when(t.next_due_reminder)}</dd></>}
        <dt>Raised</dt><dd>{when(t.created_at)} · age {ageText(t.age_hours)}{t.self_approval && " · self-approval"}</dd>
        {t.links?.length > 0 && (
          <>
            <dt>Linked</dt>
            <dd>{t.links.map((l) => (
              <a key={l.ticket_number} href={`#/p2p-tickets/${l.ticket_number}`} className="pill">{linkLabel(l)}</a>
            ))}</dd>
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
              {noteAuthor(n, t)} · {when(n.created_at)}
              {n.email_status && ` · email ${n.email_status}`}
            </small>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Batch P2.4 (stage 8): the purchase order, finance agents only (P2P sends po only to them). Raised: number,
 *  date, vendor, amounts, dates, penalty and the PDF (always a download). On hold: why, and "Raise PO again" for
 *  the assigned agent, which runs every check again in P2P (the budget lock included). */
/** C3: amend the PO before any invoice or delivery (Deliver by, a lower quantity, the delivery address). */
function AmendPo({ t, onSaved, failed }) {
  const po = t.po;
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState({ deliver_by: po.deliver_by, quantity: Number(po.quantity),
    delivery_address: po.delivery_address, reason: "" });
  const [error, setError] = useState(null);
  const problem = amendProblem(form, po);
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value });
  async function send() {
    setError(null);
    try {
      await call("p2p", `/tickets/${t.ticket_number}/po/amend`, { method: "POST", json: amendBody(form, po) });
      setOpen(false);
      await onSaved();
    } catch (err) {
      await failed(setError)(err);
    }
  }
  if (!open) return <button className="ghost small" onClick={() => setOpen(true)}>Amend PO…</button>;
  return (
    <div className="card inset">
      <p className="muted small">
        A new version (Rev {po.revision + 1}) is emailed to the vendor. Prices cannot change; the quantity can only
        go down. A new Deliver by asks the vendor to confirm the date again.
      </p>
      <div className="row tight">
        <label>Deliver by <input type="date" value={form.deliver_by} onChange={set("deliver_by")} /></label>
        <label>Quantity ({po.unit}) <input type="number" min="0" step="any" value={form.quantity} onChange={set("quantity")} /></label>
      </div>
      <label>Delivery address
        <textarea rows={2} maxLength={500} value={form.delivery_address} onChange={set("delivery_address")} />
      </label>
      <input value={form.reason} onChange={set("reason")} maxLength={MAX_REASON}
        placeholder="Reason (kept in the audit trail)" aria-label="Amend reason" />
      <div className="row tight">
        <ActionButton disabled={Boolean(problem)} onClick={send}>Send Rev {po.revision + 1} to the vendor</ActionButton>
        <button type="button" className="ghost small" onClick={() => setOpen(false)}>Cancel</button>
      </div>
      {problem && <p className="muted small">{problem}</p>}
      <ErrorNote error={error} />
    </div>
  );
}

function PoPanel({ t, userId, onSaved, failed }) {
  const po = t.po;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  async function retry() {
    setBusy(true);
    setError(null);
    try {
      await call("p2p", `/tickets/${t.ticket_number}/po/retry`, { method: "POST" });
      await onSaved();
    } catch (err) {
      await failed(setError)(err);
    } finally {
      setBusy(false);
    }
  }

  async function download(revision = null) {
    setError(null);
    try {
      const response = await call("p2p", poPdfPath(t.ticket_number, revision), { raw: true });
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = poVersionFileName(po.po_number, revision === null ? po.revision : revision);
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err);
    }
  }

  return (
    <div className="card">
      <h4>Purchase order <span className={`pill ${poTone(po)}`}>{poStateLabel(po)}</span></h4>
      {po.state === "raised" ? (
        <>
          <dl className="facts">
            <dt>PO number</dt>
            <dd className="mono">{po.shown_number || po.po_number} · {poDate(po.po_date)}
              {po.revision > 0 && <span className="pill warn"> Rev {po.revision}</span>}</dd>
            <dt>Vendor</dt><dd><b className="mono">{po.vendor_code}</b> {po.vendor_name}</dd>
            <dt>Amount</dt>
            <dd>
              {rupees(po.amount_excl_gst)} excl. GST + GST {rupees(po.gst_amount)} = <b>{rupees(po.total_incl_gst)}</b>
              {po.quote_total && po.quote_total !== po.total_incl_gst && (
                <span className="muted small"> (vendor quoted {rupees(po.quote_total)})</span>
              )}
            </dd>
            <dt>Deliver by</dt>
            <dd>{poDate(po.deliver_by)} ({po.delivery_days} days after the PO) · requested by {poDate(po.requested_by)}</dd>
            <dt>Payment terms</dt><dd>{po.payment_terms}</dd>
            <dt>Late penalty</dt><dd>{penaltyText(po.penalty)}</dd>
            <dt>Vendor's date</dt>
            <dd>
              <span className={`pill ${deliveryDateTone(po)}`}>{deliveryDateLabel(po)}</span>
              {po.latest_reply && (
                <span className="muted small"> · latest reply {when(po.latest_reply.created_at)}
                  {po.latest_reply.reason && ` (${po.latest_reply.reason})`}</span>
              )}
              {replyFlagLines(po.latest_reply).map((l) => <div key={l.flag} className={l.className}>{l.text}</div>)}
            </dd>
          </dl>
          <button className="ghost small" onClick={() => download()}>Download PDF</button>
          {canSetDeliveryDate(t, userId) && (
            <SetDeliveryDate t={t} onSaved={onSaved} failed={failed} />
          )}
          {canAmendPo(t, userId) && <AmendPo t={t} onSaved={onSaved} failed={failed} />}
          {!po.can_amend && po.why_not_amend && <p className="muted small">Amend PO: {po.why_not_amend}</p>}
          {po.versions?.length > 0 && (
            <details>
              <summary className="small">Earlier versions ({po.versions.length})</summary>
              <ul className="small">
                {po.versions.map((v) => (
                  <li key={v.revision}>
                    Rev {v.revision}{v.current && " (current)"} · {when(v.created_at)} · {versionChangeText(v.changes)}
                    {v.reason && ` · ${v.reason}`}{" "}
                    <button className="ghost small" onClick={() => download(v.revision)}>Download</button>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </>
      ) : (
        <p className="small">
          {po.state === "on_hold"
            ? "The purchase order waits for a person. Fix the cause (see the latest work note), then raise it again."
            : "The purchase order has not been raised yet."}
        </p>
      )}
      {canRetryPo(t, userId) && (
        <ActionButton disabled={busy} onClick={retry}>Raise PO again</ActionButton>
      )}
      {po.state !== "raised" && !isAssignedAgent(t, userId) && (
        <p className="muted small">Only the assigned finance agent can raise it again (reassign the ticket first).</p>
      )}
      <ErrorNote error={error} />
    </div>
  );
}

/** Batch P3.1 (stage 9): the vendor's delivery + invoice emails, finance agents only (P2P sends delivery only to
 *  them). Each invoice: fields and lines with their checks, flags (red until reviewed), due date, the PDF (always a
 *  download). The requester's confirmation and the next reminder. The ASSIGNED agent corrects values, marks the
 *  invoice reviewed and records the confirmation for the requester (with a reason). */
function DeliveryPanel({ t, userId, onSaved, failed }) {
  const d = t.delivery;
  const [recording, setRecording] = useState(false);
  async function record(body) {
    await call("p2p", `/tickets/${t.ticket_number}/delivery/record`, { method: "POST", json: body });
    setRecording(false);
    await onSaved();
  }
  return (
    <div className="card">
      <h4>Delivery and invoice{" "}
        {d.confirmation
          ? <span className={`pill ${d.confirmation.outcome === "received_ok" ? "ok" : "bad"}`}>
              {outcomeLabel(d.confirmation.outcome)}</span>
          : d.awaiting_confirmation && (
            <span className={`pill ${d.unconfirmed_after_alert ? "bad" : "warn"}`}>Waiting for the requester</span>)}
      </h4>
      {mismatchWarning(t.context?.vendor_warning) && (
        <p className="muted small">{mismatchWarning(t.context.vendor_warning)}</p>
      )}
      <dl className="facts">
        <dt>Requester</dt>
        <dd>
          {d.confirmation ? confirmationText(d.confirmation)
            : d.awaiting_confirmation ? `Not confirmed yet · ${d.reminders_sent} reminder(s) sent`
              + (d.agent_alerted ? " · you were emailed on day 4" : "") : "No delivery confirmation asked yet"}
          {d.confirmation?.description && <div className="muted small">“{d.confirmation.description}”</div>}
        </dd>
        {d.next_reminder && <><dt>Next reminder</dt><dd>{when(d.next_reminder)}</dd></>}
      </dl>
      {canRecordDelivery(t, userId) && (recording
        ? <>
            <DeliveryAnswerForm ordered={d.quantity_ordered} unit={d.unit} needsReason send={record} />
            <button className="ghost small" onClick={() => setRecording(false)}>Cancel</button>
          </>
        : <button className="ghost small" onClick={() => setRecording(true)}>Record confirmation…</button>)}
      {d.awaiting_confirmation && !isAssignedAgent(t, userId) && (
        <p className="muted small">Only the assigned finance agent can record the confirmation (reassign first).</p>
      )}
      {(d.earlier_confirmations || []).map((c) => (
        <p key={c.round} className="muted small">Round {c.round}: {confirmationText(c)}</p>
      ))}
      {splitInvoices(d.invoices).current.map((inv) => (
        <InvoiceDetail key={inv.invoice_id} t={t} inv={inv} editable={canEditInvoice(t, userId)} onSaved={onSaved}
          failed={failed} />
      ))}
      {splitInvoices(d.invoices).earlier.length > 0 && (
        <details className="muted">
          <summary className="small">Earlier invoices ({splitInvoices(d.invoices).earlier.length})</summary>
          {splitInvoices(d.invoices).earlier.map((inv) => (
            <InvoiceDetail key={inv.invoice_id} t={t} inv={inv} editable={false} onSaved={onSaved} failed={failed} />
          ))}
        </details>
      )}
      {d.other_emails.map((e) => (
        <div key={e.email_id} className="panel small">
          <b>{e.kind === "duplicate" ? "Duplicate invoice blocked"
            : e.kind === "replacement" ? "Delivered again (same invoice)" : "Email not attached to this PO"}</b>{" "}
          · {e.vendor_code} · {when(e.received_at)}
          {e.flags.map((f) => (
            <div key={f} className={e.dismissed || e.kind === "replacement" ? "muted" : "error-text"}>
              {e.flag_text?.[f] ?? quoteFlagText(f)}</div>
          ))}
          {e.dismissed && <div className="muted">Dismissed: {e.dismiss_reason}</div>}
          {e.kind === "unmatched" && !e.dismissed && canEditInvoice(t, userId) && (
            <ReasonAction label="Dismiss…" placeholder="Reason, e.g. the vendor sent it again with the right reference"
              send={(reason) => call("p2p", `/tickets/${t.ticket_number}/emails/${e.email_id}/dismiss`,
                { method: "POST", json: { reason } })} onSaved={onSaved} failed={failed} />
          )}
        </div>
      ))}
    </div>
  );
}

/** P3.2: a button that opens a reason box (Set aside, Dismiss, the EX decisions). P2P checks the reason again. */
function ReasonAction({ label, placeholder = "Reason (kept in the audit trail)", send, onSaved, failed, submit }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [error, setError] = useState(null);
  const problem = reasonProblem(reason);
  async function go() {
    setError(null);
    try {
      await send(reason.trim());
      setOpen(false);
      setReason("");
      await onSaved();
    } catch (err) {
      await failed(setError)(err);
    }
  }
  if (!open) return <button className="ghost small" onClick={() => setOpen(true)}>{label}</button>;
  return (
    <div className="row tight">
      <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={MAX_REASON}
        placeholder={placeholder} aria-label={`${label.replace("…", "")} reason`} />
      <ActionButton disabled={Boolean(problem)} onClick={go}>{submit || label.replace("…", "")}</ActionButton>
      <button type="button" className="ghost small" onClick={() => setOpen(false)}>Cancel</button>
      <ErrorNote error={error} />
    </div>
  );
}

/** C1: the assigned agent stops a fresh RFQ (a reason), then asks the old vendor to extend its quote or closes the
 *  ticket. After "extend", the agent enters the vendor's new validity date and the PO is raised. */
function FreshRfqPanel({ t, userId, onSaved, failed }) {
  const f = t.fresh_rfq;
  const n = t.ticket_number;
  const mine = t.assigned_agent_id === userId;
  const [until, setUntil] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState(null);
  const stop = (next) => (why) => call("p2p", `/tickets/${n}/rfq/stop-fresh`, { method: "POST", json: { reason: why, next } });
  async function extend() {
    setError(null);
    try {
      await call("p2p", `/tickets/${n}/rfq/extend-quote`, { method: "POST", json: { valid_until: until, reason: reason.trim() } });
      await onSaved();
    } catch (err) {
      await failed(setError)(err);
    }
  }
  return (
    <div className="card">
      <h4>Fresh RFQ <span className="pill">round {f.round}</span></h4>
      {!mine && <p className="muted small">Only the assigned finance agent can stop the fresh RFQ or extend the quote.</p>}
      {mine && f.can_stop && (
        <>
          <p className="muted small">
            Stop asking for fresh quotes, then either ask the old vendor to extend its expired quote or close the ticket.
            Every timer of this RFQ stops.
          </p>
          <div className="row">
            <ReasonAction label="Stop and ask to extend the quote…" send={stop("extend_quote")} onSaved={onSaved}
              failed={failed} submit="Stop and ask vendor" />
            <ReasonAction label="Stop and close the ticket…" send={stop("close")} onSaved={onSaved} failed={failed}
              submit="Stop and close" />
          </div>
        </>
      )}
      {mine && f.awaiting_extension && (
        <>
          <p className="muted small">
            The old vendor was asked to extend its quote. Enter the new validity date from the vendor's reply; the
            purchase order is then raised (every PO check and the budget run again).
          </p>
          <div className="row tight">
            <label>Valid until <input type="date" value={until} onChange={(e) => setUntil(e.target.value)} /></label>
            <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={MAX_REASON}
              placeholder="Reason (e.g. vendor email of today)" aria-label="Extend quote reason" />
            <ActionButton disabled={!until || !reason.trim()} onClick={extend}>Extend quote and raise PO</ActionButton>
          </div>
          <ErrorNote error={error} />
        </>
      )}
    </div>
  );
}

/** P3.2 (stage 10): PO / invoice / received side by side; every difference is a red row. Finance agents only. */
function MatchPanel({ t }) {
  const m = t.match;
  const latest = m.latest;
  return (
    <div className="card">
      <h4>Match{" "}
        {latest ? <span className={`pill ${latest.passed ? "ok" : "bad"}`}>{latest.passed ? "Passed" : "Failed"}</span>
          : <span className="pill warn">Not run yet</span>}
      </h4>
      {m.waiting && <p className="muted small">{matchWaitingText(m.waiting)}</p>}
      {latest && (
        <>
          <p className="muted small">
            Round {latest.round} · invoice {latest.invoice_number || "–"} · {when(latest.created_at)} · total tolerance{" "}
            {rupees(latest.tolerance_inr)}{latest.basis === "received_qty" && " · expects the quantity received"}
          </p>
          <table>
            <thead><tr><th>Line</th><th>Value</th><th>PO</th><th>Invoice</th><th>Received</th></tr></thead>
            <tbody>
              {latest.rows.map((row) => (
                <tr key={`${row.line_no}-${row.field}`} className={row.ok ? "" : "row-bad"}>
                  <td>{row.line_no ?? "–"}</td>
                  <td>{row.label}{!row.ok && <span className="error-text"> ✗</span>}</td>
                  <td className="mono small">{matchValue(row, "po")}</td>
                  <td className="mono small">{matchValue(row, "invoice")}</td>
                  <td className="mono small">{matchValue(row, "received")}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!latest.passed && latest.difference_text.map((line) => (
            <div key={line} className="error-text small">{line}</div>
          ))}
        </>
      )}
      <p className="small">
        {m.ft_ticket_number && <>Finance tracking <a href={`#/p2p-tickets/${m.ft_ticket_number}`} className="mono">
          {m.ft_ticket_number}</a></>}
        {m.open_exception && <> · open exception <a href={`#/p2p-tickets/${m.open_exception.ticket_number}`}
          className="mono">{m.open_exception.ticket_number}</a> ({exceptionKindLabel(m.open_exception.kind)})</>}
      </p>
      {m.earlier.length > 0 && (
        <details className="small">
          <summary>Earlier runs ({m.earlier.length})</summary>
          {m.earlier.map((r) => (
            <div key={r.match_id} className="muted">
              Round {r.round} · {when(r.created_at)} · {r.passed ? "passed" : `failed: ${r.difference_text.join("; ")}`}
            </div>
          ))}
        </details>
      )}
    </div>
  );
}

/** P3.2: the EX ticket. Every exception ends in a person's decision; only the RT's assigned agent acts. */
function ExceptionPanel({ t, onSaved, failed }) {
  const ex = t.exception;
  const a = ex.actions;
  const path = (action) => exceptionPath(t.ticket_number, action);
  const post = (action, json) => call("p2p", path(action), { method: "POST", ...(json ? { json } : {}) });
  const [returnedOn, setReturnedOn] = useState(todayIst());
  const [returnNote, setReturnNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  async function run(action, json) {
    setBusy(true);
    setError(null);
    try {
      await post(action, json);
      await onSaved();
    } catch (err) {
      await failed(setError)(err);
    } finally {
      setBusy(false);
    }
  }
  const last = ex.last_match;
  const diffs = exceptionDifferences(ex, (iso) => poDate(iso?.slice(0, 10)));
  return (
    <div className="card">
      <h4>Exception · {exceptionKindLabel(ex.kind)}{" "}
        <span className={`pill ${ex.status === "open" ? "bad" : "ok"}`}>{exceptionStatusText(ex)}</span></h4>
      <p className="small">
        For <a href={`#/p2p-tickets/${ex.rt_ticket_number}`} className="mono">{ex.rt_ticket_number}</a> ·{" "}
        {ex.po_number} · finance tracking{" "}
        <a href={`#/p2p-tickets/${ex.ft_ticket_number}`} className="mono">{ex.ft_ticket_number}</a>
        {ex.round && ` · delivery round ${ex.round}`}
      </p>
      {ex.reason && <p className="small">Reason: {ex.reason}</p>}
      {diffs.mode === "open" && (
        <>
          <b className="small">{diffs.heading}</b>
          {last.difference_text.map((line) => <div key={line} className={diffs.className}>{line}</div>)}
        </>
      )}
      {diffs.mode === "passed" && (
        <>
          <p className="small"><b>{diffs.resolvedText}</b></p>
          <details className={diffs.className}>
            <summary>{diffs.heading} ({(ex.runs || []).length})</summary>
            {(ex.runs || []).map((r) => (
              <div key={r.match_id}>Round {r.round} · {when(r.created_at)}: {r.difference_text.join("; ")}</div>
            ))}
          </details>
        </>
      )}
      {diffs.mode === "agent" && (
        <>
          <b className="small muted">{diffs.heading}</b>
          {last.difference_text.map((line) => <div key={line} className={diffs.className}>{line}</div>)}
        </>
      )}
      <dl className="facts">
        {ex.returned_on && <><dt>Returned on</dt><dd>{poDate(ex.returned_on)} · {ex.return_note}</dd></>}
        {ex.rest_expected && <><dt>Rest</dt><dd>The vendor will send the rest</dd></>}
        {ex.undelivered_closed_qty && (
          <><dt>Undelivered</dt><dd>{ex.undelivered_closed_qty} closed · {ex.undelivered_reason}</dd></>)}
        {ex.waiting_for_requester && <><dt>Requester</dt><dd>Waiting for the delivery confirmation</dd></>}
      </dl>
      {ex.emails.length > 0 && (
        <details className="small" open>
          <summary>Emails ({ex.emails.length})</summary>
          {ex.emails.map((e) => <div key={e.created_at + e.subject} className="muted">{when(e.created_at)} · {e.subject}</div>)}
        </details>
      )}
      {ex.status === "open" && !ex.is_assigned_agent && (
        <p className="muted small">Only the finance agent assigned to {ex.rt_ticket_number} decides (reassign the RT
          first; its FT and EX follow).</p>
      )}
      {a.record_return && (
        <div className="row tight">
          <b className="small">Returned on</b>
          <input type="date" value={returnedOn} max={todayIst()} onChange={(e) => setReturnedOn(e.target.value)}
            aria-label="Returned on" />
          <input value={returnNote} onChange={(e) => setReturnNote(e.target.value)} maxLength={MAX_REASON}
            placeholder="Note, e.g. courier picked it up" aria-label="Return note" />
          <ActionButton disabled={busy || Boolean(reasonProblem(returnNote))}
            onClick={() => run("return", { returned_on: returnedOn, note: returnNote.trim() })}>Record return</ActionButton>
        </div>
      )}
      <div className="row tight">
        {a.delivered && (
          <ReasonAction label={ex.kind === "return" ? "Replacement delivered…" : "Rest delivered…"}
            placeholder="Reason, e.g. handed over at reception" send={(reason) => post("delivered", { reason })}
            onSaved={onSaved} failed={failed} />
        )}
        {a.rest_coming && (
          <ActionButton disabled={busy} onClick={() => run("rest-coming")}>Vendor sends the rest</ActionButton>
        )}
        {a.close_undelivered && (
          <ReasonAction label="Close undelivered quantity…" placeholder="Reason, e.g. vendor out of stock"
            send={(reason) => post("close-undelivered", { reason })} onSaved={onSaved} failed={failed} />
        )}
        {a.email_vendor && (
          <ActionButton disabled={busy} onClick={() => run("email-vendor")}>Email the vendor again</ActionButton>
        )}
        {a.resolve && (
          <ReasonAction label="Close as resolved…" submit="Close as resolved"
            placeholder="Reason, e.g. credit note received" send={(reason) => post("resolve", { reason })}
            onSaved={onSaved} failed={failed} />
        )}
      </div>
      {a.resolve && <p className="muted small">Close as resolved also closes {ex.rt_ticket_number}; the finance
        tracking ticket records that the match did not pass.</p>}
      <ErrorNote error={error} />
    </div>
  );
}

/** P3.2 + P4.1: the FT ticket. The payable (gross, late penalty, waivers, deductions, net) and, for the assigned
 *  agent, Waive penalty / Add deduction / Withdraw / Record payment / Reverse payment. The bot never pays: the
 *  agent pays in the bank or ERP and records it here. P2P checks every rule again. */
function FinancePanel({ t, onSaved, failed }) {
  const f = t.finance;
  const a = f.actions || {};
  const base = `/tickets/${t.ticket_number}/payment`;
  const post = (path, json) => call("p2p", `${base}${path}`, { method: "POST", json });
  const p = f.payable;
  return (
    <div className="card">
      <h4>Finance tracking{" "}
        <span className={`pill ${paymentTone(f.payment_state)}`}>{paymentStateLabel(f.payment_state)}</span></h4>
      {p && (
        <table className="small">
          <tbody>
            {payableLines(p).map((row) => (
              <tr key={row.label}>
                <td>{row.label}</td>
                <td>{row.strong ? <b>{row.value}</b> : row.value}
                  {row.strong && !f.match_passed && <span className="error-text"> · Match not passed</span>}</td>
              </tr>
            ))}
            <tr><td>Due date</td><td>{poDate(f.due_date)}</td></tr>
          </tbody>
        </table>
      )}
      {f.adjustments?.filter((x) => x.kind !== "reversal").map((x) => (
        <div key={x.id} className={`small ${x.status === "withdrawn" ? "muted" : ""}`}>
          {adjustmentLabel(x.kind)} {rupees(x.amount)} · {x.reason}
          {x.status === "withdrawn" ? ` · withdrawn: ${x.withdrawn_reason}` : ""}
          {a.withdraw && x.status === "active" && (
            <> <ReasonAction label="Withdraw…" placeholder="Why it is withdrawn"
              send={(reason) => post(`/adjustments/${x.id}/withdraw`, { reason })} onSaved={onSaved}
              failed={failed} /></>
          )}
        </div>
      ))}
      {f.payment && (
        <p className="small">
          <b>Paid {rupees(f.payment.amount_paid)}</b> on {poDate(f.payment.paid_on)} · UTR{" "}
          <span className="mono">{f.payment.utr}</span>
          {f.payment.amount_differs && <> · <span className="error-text">differs from net
            {" "}{rupees(f.payment.net_payable)}: {f.payment.difference_reason}</span></>}
          {f.payment.note && <> · {f.payment.note}</>}
        </p>
      )}
      {f.earlier_payments?.map((x) => (
        <p key={x.payment_id} className="small muted">
          Reversed: {rupees(x.amount_paid)} on {poDate(x.paid_on)}, UTR {x.utr} · {x.reversal_reason}
        </p>
      ))}
      <div className="row tight">
        {a.waive && (
          <AmountReasonAction label="Waive penalty…" max={Number(p.penalty) - Number(p.waived)}
            placeholder="Reason, e.g. delay caused by us" send={(json) => post("/waive", json)}
            onSaved={onSaved} failed={failed} />
        )}
        {a.deduct && (
          <AmountReasonAction label="Add deduction…" max={Number(p.net)} placeholder="Reason, e.g. TDS 1% or credit note"
            send={(json) => post("/deductions", json)} onSaved={onSaved} failed={failed} />
        )}
        {a.reverse && (
          <ReasonAction label="Reverse payment…" submit="Reverse payment" placeholder="Reason, e.g. wrong UTR typed"
            send={(reason) => post("/reverse", { reason })} onSaved={onSaved} failed={failed} />
        )}
      </div>
      {a.record && <RecordPayment t={t} onSaved={onSaved} failed={failed} />}
      {(a.record || a.reverse) && <p className="muted small">Pay in the bank or ERP first, then record it here. Never
        enter bank account numbers.</p>}
      <dl className="facts">
        <dt>Request</dt><dd><a href={`#/p2p-tickets/${f.rt_ticket_number}`} className="mono">{f.rt_ticket_number}</a>
          {" "}· {statusLabel(f.rt_status, "staff")} · {f.po_number}</dd>
        <dt>Invoice</dt><dd>{f.invoice_number || "–"} · {rupees(f.grand_total)} incl. GST · due{" "}
          {f.due_date ? poDate(f.due_date) : "not known yet"}</dd>
        <dt>Match</dt><dd>{f.match_passed ? "Passed"
          : f.closed_by_agent_decision ? `Not passed; closed by agent decision: ${f.decision_reason}` : "Not passed yet"}</dd>
      </dl>
      {f.exceptions.map((e) => (
        <div key={e.ticket_number} className="small">
          <a href={`#/p2p-tickets/${e.ticket_number}`} className="mono">{e.ticket_number}</a> ·{" "}
          {exceptionKindLabel(e.kind)} · {exceptionStatusText(e)}
        </div>
      ))}
    </div>
  );
}

/** P4.1: a button that opens an amount + reason box (Waive penalty, Add deduction). */
function AmountReasonAction({ label, max, placeholder, send, onSaved, failed }) {
  const [open, setOpen] = useState(false);
  const [amount, setAmount] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState(null);
  const problem = adjustmentProblem(amount, max, reason);
  async function go() {
    setError(null);
    try {
      await send({ amount: moneyValue(amount), reason: reason.trim() });     // "1,500" is sent as "1500"
      setOpen(false);
      setAmount("");
      setReason("");
      await onSaved();
    } catch (err) {
      await failed(setError)(err);
    }
  }
  if (!open) return <button className="ghost small" onClick={() => setOpen(true)}>{label}</button>;
  const name = label.replace("…", "");
  return (
    <div className="row tight">
      <input value={amount} onChange={(e) => setAmount(e.target.value)} inputMode="decimal" placeholder="Amount (₹)"
        aria-label={`${name} amount`} />
      <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={MAX_REASON}
        placeholder={placeholder} aria-label={`${name} reason`} />
      <ActionButton disabled={Boolean(problem)} onClick={go}>{name}</ActionButton>
      <button type="button" className="ghost small" onClick={() => setOpen(false)}>Cancel</button>
      {amount && problem && <span className="muted small">{problem}</span>}
      <ErrorNote error={error} />
    </div>
  );
}

/** P4.1: Record payment (date, amount prefilled with the net, UTR, note; a reason when the amount differs). */
function RecordPayment({ t, onSaved, failed }) {
  const f = t.finance;
  const [open, setOpen] = useState(false);
  const net = f.payable?.net ?? "";
  const [form, setForm] = useState({ paidOn: todayIst(), amount: net, utr: "", note: "", reason: "" });
  const [typed, setTyped] = useState(false);        // has the agent typed in the amount box?
  const [error, setError] = useState(null);
  const set = (key) => (e) => {
    if (key === "amount") setTyped(true);
    setForm({ ...form, [key]: e.target.value });
  };
  useEffect(() => {                                   // a waiver / deduction changed the net: follow it
    setForm((old) => ({ ...old, amount: prefilledAmount(old.amount, typed, net) }));
  }, [net, typed]);
  const problem = paymentProblem(form, f);
  const differs = amountDiffers(form.amount, f.payable?.net);
  async function go() {
    setError(null);
    try {
      await call("p2p", `/tickets/${t.ticket_number}/payment`, { method: "POST", json: {
        paid_on: form.paidOn, amount_paid: moneyValue(form.amount), utr: form.utr.trim(),
        note: form.note.trim() || null, difference_reason: differs ? form.reason.trim() : null } });
      setOpen(false);
      await onSaved();
    } catch (err) {
      await failed(setError)(err);
    }
  }
  if (!open) return <button onClick={() => setOpen(true)}>Record payment…</button>;
  return (
    <div className="card">
      <div className="row tight">
        <label className="small">Paid on <input type="date" value={form.paidOn} max={todayIst()}
          onChange={set("paidOn")} /></label>
        <label className="small">Amount paid (₹) <input value={form.amount} inputMode="decimal"
          onChange={set("amount")} /></label>
        <label className="small">UTR / payment reference <input value={form.utr} maxLength={30}
          onChange={set("utr")} className="mono" /></label>
      </div>
      {differs && (
        <input value={form.reason} onChange={set("reason")} maxLength={MAX_REASON}
          placeholder={`Why it differs from the net payable ${rupees(f.payable?.net)}`}
          aria-label="Reason the amount differs" />
      )}
      <input value={form.note} onChange={set("note")} maxLength={MAX_REASON}
        placeholder={f.match_passed ? "Note (optional)" : "Note (needed: match not passed, unless a deduction exists)"}
        aria-label="Payment note" />
      <div className="row tight">
        <ActionButton disabled={Boolean(problem)} onClick={go}>Record payment</ActionButton>
        <button type="button" className="ghost small" onClick={() => setOpen(false)}>Cancel</button>
        {problem && <span className="muted small">{problem}</span>}
      </div>
      <ErrorNote error={error} />
    </div>
  );
}

const INVOICE_LINE_FIELDS = [["description", "Item"], ["quantity", "Qty"], ["unit_price", "Unit price (excl. GST)"],
  ["gst_percent", "GST %"]];

function InvoiceDetail({ t, inv, editable, onSaved, failed }) {
  const [edit, setEdit] = useState(null);        // {field, label, line_no?}
  const [value, setValue] = useState("");
  const [reason, setReason] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const base = `/tickets/${t.ticket_number}/invoices/${inv.invoice_id}`;

  async function run(action) {
    setBusy(true);
    setError(null);
    try {
      await action();
      setEdit(null);
      await onSaved();
    } catch (err) {
      await failed(setError)(err);
    } finally {
      setBusy(false);
    }
  }

  const start = (target, current) => { setEdit(target); setValue(current ?? ""); setReason(""); };
  const saveField = (event) => {
    event.preventDefault();
    const path = edit.line_no ? `${base}/lines/${edit.line_no}/${edit.field}` : `${base}/fields/${edit.field}`;
    run(() => call("p2p", path, { method: "POST", json: { value: value.trim(), reason: reason.trim() } }));
  };
  const reviewed = () => run(() => call("p2p", `${base}/reviewed`, { method: "POST", json: { note: note.trim() || null } }));

  async function download() {
    setError(null);
    try {
      const response = await call("p2p", invoicePdfPath(t.ticket_number, inv.invoice_id), { raw: true });
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = invoiceFileName(t.ticket_number, inv.invoice_id);
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err);
    }
  }

  const nextLine = (inv.lines || []).length + 1;
  return (
    <div className="panel">
      <h4>Invoice <span className={`pill ${invoiceTone(inv.status)}`}>{invoiceStatusLabel(inv.status)}</span>
        {!inv.first && inv.flags.includes("second_invoice") && <span className="pill warn">Second invoice</span>}</h4>
      {inv.set_aside && <p className="muted small">Set aside: {inv.set_aside_reason}</p>}
      {inv.can_set_aside && editable && (
        <ReasonAction label="Set aside…" placeholder="Reason, e.g. a copy of the same invoice"
          send={(reason) => call("p2p", `${base}/set-aside`, { method: "POST", json: { reason } })}
          onSaved={onSaved} failed={failed} />
      )}
      <p className="muted small">
        Received {when(inv.received_at)} · due date <b>{inv.due_date ? poDate(inv.due_date) : "not known yet"}</b>
        {inv.payment_days != null && ` (${inv.payment_days} days after the invoice)`}
        {inv.reviewed && ` · reviewed ${when(inv.reviewed_at)}`}
      </p>
      {invoiceFlagLines(inv).map((l) => <div key={l.flag} className={l.className}>{l.text}</div>)}
      <table>
        <thead><tr><th>Field</th><th>Value</th><th>From</th><th>Check</th>{editable && <th />}</tr></thead>
        <tbody>
          {inv.fields.map((f) => (
            <tr key={f.field}>
              <td>{f.label}</td>
              <td className="mono">{f.value ?? "–"}</td>
              <td className="small">{quoteSourceLabel(f.source)}</td>
              <td className="small">
                <span className={`pill ${quoteCheckTone(f.check)}`}>{quoteCheckLabel(f.check)}</span>
                {f.reason && <div className="muted">{f.reason}</div>}
              </td>
              {editable && (
                <td>{f.field !== "lines" && (
                  <button className="ghost small" onClick={() => start({ field: f.field, label: f.label }, f.value)}>
                    Correct…</button>)}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
      <table>
        <thead><tr><th>#</th>{INVOICE_LINE_FIELDS.map(([, label]) => <th key={label}>{label}</th>)}<th>Amount</th></tr></thead>
        <tbody>
          {(inv.lines || []).map((l) => (
            <tr key={l.line_no}>
              <td>{l.line_no}</td>
              {INVOICE_LINE_FIELDS.map(([name, label]) => {
                const c = invoiceLineCheck(l, name);
                return (
                  <td key={name} className="small">
                    <span className="mono">{l[name] ?? "–"}</span>{" "}
                    {c.check !== "ok" && <span className={`pill ${quoteCheckTone(c.check)}`}>{quoteCheckLabel(c.check)}</span>}
                    {c.reason && <div className="muted">{c.reason}</div>}
                    {editable && (
                      <button className="ghost small"
                        onClick={() => start({ field: name, label: `Line ${l.line_no} ${label}`, line_no: l.line_no }, l[name])}>
                        Correct…</button>
                    )}
                  </td>
                );
              })}
              <td className="mono small">{l.amount_excl_gst ? rupees(l.amount_excl_gst) : "–"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {editable && nextLine <= 20 && (
        <button className="ghost small"
          onClick={() => start({ field: "description", label: `Line ${nextLine} Item (new line)`, line_no: nextLine }, "")}>
          Add line {nextLine}…</button>
      )}
      {edit && (
        <form className="row tight" onSubmit={saveField}>
          <b className="small">{edit.label}</b>
          <input value={value} onChange={(e) => setValue(e.target.value)} maxLength={200} aria-label="New value"
            placeholder={/date/.test(edit.field) ? "YYYY-MM-DD" : ""} />
          <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={MAX_REASON}
            placeholder="Reason (kept in the audit trail)" aria-label="Reason" />
          <button disabled={busy || !value.trim() || !reason.trim()}>Save</button>
          <button type="button" className="ghost" onClick={() => setEdit(null)}>Cancel</button>
        </form>
      )}
      {inv.attachments.length > 0 && (
        <p className="small">
          PDF · {Math.ceil(inv.attachments[0].size_bytes / 1024)} KB
          {inv.attachments[0].pages != null && ` · ${inv.attachments[0].pages} page(s)`} · sha256{" "}
          <span className="mono">{inv.attachments[0].sha256.slice(0, 12)}…</span>{" "}
          <button className="ghost small" onClick={download}>Download invoice</button>
        </p>
      )}
      {editable && canMarkReviewed(inv) && (
        <div className="row tight">
          <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={MAX_REASON}
            placeholder="Note (optional)" aria-label="Review note" />
          <ActionButton disabled={busy || !invoiceChecksOk(inv)} onClick={reviewed}>Mark reviewed</ActionButton>
          {!invoiceChecksOk(inv) && <span className="muted small">Fill or correct the values that fail a check first.</span>}
        </div>
      )}
      <ErrorNote error={error} />
    </div>
  );
}

/** Batch P2.5 (owner decision Q5): the assigned agent sets the vendor's delivery date with a reason, e.g. when
 *  the reply needs review or the vendor confirmed by phone. "Deliver by" on the PO never changes. */
function SetDeliveryDate({ t, onSaved, failed }) {
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState(t.po?.vendor_delivery_date ?? "");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const problem = deliveryDateProblem(value, reason, t.po?.po_date);

  async function save(event) {
    event.preventDefault();
    if (problem) return;
    setBusy(true);
    setError(null);
    try {
      await call("p2p", `/tickets/${t.ticket_number}/po/delivery-date`, { method: "POST",
        json: { date: value, reason: reason.trim() } });
      setOpen(false);
      await onSaved();
    } catch (err) {
      await failed(setError)(err);
    } finally {
      setBusy(false);
    }
  }

  if (!open) return <button className="ghost small" onClick={() => setOpen(true)}>Set delivery date…</button>;
  return (
    <form className="panel" onSubmit={save}>
      <div className="row tight">
        <input type="date" value={value} min={t.po?.po_date} onChange={(e) => setValue(e.target.value)}
          aria-label="Delivery date" />
        <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={MAX_REASON}
          placeholder="Reason, e.g. confirmed by phone" aria-label="Reason" />
        <button disabled={busy || Boolean(problem)}>Save</button>
        <button type="button" className="ghost" onClick={() => setOpen(false)}>Cancel</button>
      </div>
      {problem && (value || reason) && <p className="muted small">{problem}</p>}
      <ErrorNote error={error} />
    </form>
  );
}

/** Batch P2.1: each vendor asked for a quote, with status, sent and due time (finance agents only).
 *  P2.2: and its quote (open a row to see the fields). */
function RfqPanel({ t, userId, onSaved, failed }) {
  const [open, setOpen] = useState(null);   // vendor code of the open quote
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  async function requestQuote() {
    setBusy(true);
    setError(null);
    try {
      await call("p2p", `/tickets/${t.ticket_number}/sourcing/request-quote`, { method: "POST" });
      await onSaved();
    } catch (err) {
      await failed(setError)(err);
    } finally {
      setBusy(false);
    }
  }

  if (!t.rfq) {
    // P2.5: a sourcing ticket approved on procurement's price before P2.5 needs the vendor's formal quote first
    return (
      <div className="card">
        <h4>RFQ</h4>
        <p className="muted">No RFQ yet: this sourcing ticket was approved on procurement's price. The vendor is asked
          for a formal quote (GST, payment terms, validity) before the purchase order.</p>
        {canRequestQuote(t, userId)
          ? <ActionButton disabled={busy} onClick={requestQuote}>Request the vendor's quote</ActionButton>
          : <p className="muted small">Only the assigned finance agent can request it (reassign the ticket first).</p>}
        <ErrorNote error={error} />
      </div>
    );
  }
  const rfq = t.rfq;
  return (
    <div className="card">
      <h4>RFQ</h4>
      <p className="small">
        {rfqHeader(rfq)} · sent {when(rfq.sent_at)} · quotes due {when(rfq.due_at)}
        {showFewerVendors(rfq, t) && (
          <><br /><span className="error-text">Fewer than {rfq.min_quotes} vendors asked: add vendors in Data admin,
            or go ahead with fewer quotes (add a work note).</span></>
        )}
      </p>
      {rfq.vendors.length === 0 ? <p className="muted">No active vendor is mapped to this item.</p> : (
        <table>
          <thead><tr><th>Vendor</th><th>Contact</th><th>Status</th><th>Sent</th><th>Due</th><th>Quote</th></tr></thead>
          <tbody>
            {rfq.vendors.map((v) => (
              <tr key={v.vendor_code}>
                <td><b className="mono">{v.vendor_code}</b><div className="muted small">{v.vendor_name}</div>
                  <div className="muted small">Rating {ratingText(v.vendor_rating)}</div></td>
                <td>{v.contact_person || "–"}</td>
                <td><span className={`pill ${rfqTone(v.status)}`}>{rfqStatusLabel(v.status, v.reason)}</span></td>
                <td className="small">{v.sent_at ? when(v.sent_at) : "–"}</td>
                <td className="small">{v.due_at ? when(v.due_at) : "–"}</td>
                <td className="small">
                  {v.quote ? (
                    <button className="ghost small" onClick={() => setOpen(open === v.vendor_code ? null : v.vendor_code)}>
                      <span className={`pill ${quoteTone(v.quote.status)}`}>{quoteStatusLabel(v.quote.status)}</span>
                      {v.quote.flags.length > 0 && " ⚠"}
                    </button>
                  ) : "–"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {rfq.vendors.filter((v) => v.quote && v.vendor_code === open).map((v) => (
        <QuoteDetail key={v.quote.quote_id} t={t} v={v} onSaved={onSaved} failed={failed} />
      ))}
    </div>
  );
}

/** Batch P2.3 (stage 7): the bot's recommendation (plain rule) and the agent's choice. Only the assigned agent
 *  finalises, goes ahead with fewer quotes or checks the budget again; P2P checks the same rules again. */
/** C4: 2-3 sentences about the recommendation (any finance agent). Advice only: it never changes the choice. */
function ExplainRecommendation({ t, stored, onSaved }) {
  const [shown, setShown] = useState(stored);
  const [error, setError] = useState(null);
  async function ask() {
    setError(null);
    try {
      const answer = await call("p2p", `/tickets/${t.ticket_number}/rfq/explain`, { method: "POST" });
      setShown(answer);
      if (answer.stored && !answer.cached) await onSaved();
    } catch (err) {
      setError(err);
    }
  }
  return (
    <div className="small">
      {shown ? (
        <>
          <p><b>Why:</b> {shown.text}</p>
          <p className="muted small">{explanationLabel(shown)}</p>
        </>
      ) : (
        <ActionButton className="ghost small" onClick={ask}>Explain this recommendation</ActionButton>
      )}
      {shown && !shown.stored && shown.reason === "chat_unavailable" && (
        <ActionButton className="ghost small" onClick={ask}>Try the AI explanation again</ActionButton>
      )}
      <ErrorNote error={error} />
    </div>
  );
}

function SelectionBox({ t, userId, agents, onSaved, failed }) {
  const rfq = t.rfq;
  const s = rfq.selection;
  const mine = isAssignedAgent(t, userId);
  const waitingFor = mine ? "you" : agentName(t.assigned_agent_id, agents, t.assigned_agent_name);
  const [choice, setChoice] = useState(s?.recommended_quote_id ?? "");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const problem = finaliseProblem(choice, s?.recommended_quote_id, reason);

  async function run(path, json) {
    setBusy(true);
    setError(null);
    try {
      await call("p2p", `/tickets/${t.ticket_number}/rfq/${path}`, { method: "POST", json });
      await onSaved();
    } catch (err) {
      await failed(setError)(err);
    } finally {
      setBusy(false);
    }
  }

  if (!s && !rfq.can_go_ahead) return null;
  if (isPreviousRound(t)) {
    // P3.2 small item (a): back to procurement; this box is the previous vendor's round, not a current step
    return (
      <div className="card muted">
        <h4>Finalise · previous round {rfq.round} <span className="pill">Closed</span></h4>
        <p className="small">The ticket went back to procurement after this round
          {s?.chosen_vendor_code ? ` (vendor ${s.chosen_vendor_code})` : ""}; a new round starts when procurement finds
          a vendor.</p>
      </div>
    );
  }
  return (
    <div className="card">
      <h4>Finalise {s && <span className={`pill ${selectionTone(s.status)}`}>{selectionLabel(s.status, waitingFor)}</span>}</h4>
      {!mine && <p className="muted small">Only the assigned finance agent finalises this ticket (reassign it first).</p>}
      {s?.rule && <p className="small"><b>Recommendation:</b> {s.recommended_vendor_code}. {s.rule}</p>}
      {s?.recommended_quote_id && <ExplainRecommendation t={t} stored={s.explanation} onSaved={onSaved} />}
      {s?.meets_need_by === false && <p className="error-text small">No quote can deliver by the need-by date.</p>}
      {s?.candidates?.length > 0 && (
        <table>
          <thead>
            <tr><th />{["Vendor", "Excl. GST", "Incl. GST", "Delivery", "Validity", "Payment terms"].map((h) => <th key={h}>{h}</th>)}</tr>
          </thead>
          <tbody>
            {s.candidates.map((c) => (
              <tr key={c.quote_id}>
                <td>
                  {canFinalise(t, userId) && (
                    <input type="radio" name="choice" checked={choice === c.quote_id}
                      onChange={() => setChoice(c.quote_id)} aria-label={`Choose ${c.vendor_code}`} />
                  )}
                </td>
                <td>
                  <b className="mono">{c.vendor_code}</b> {c.vendor_name}
                  {c.quote_id === s.recommended_quote_id && <span className="pill info">Recommended</span>}
                  {c.quote_id === s.chosen_quote_id && <span className="pill ok">Chosen</span>}
                  {vendorHistoryText(t.context?.vendors?.[c.vendor_code]) && (
                    <div className="muted small">{vendorHistoryText(t.context.vendors[c.vendor_code])}</div>
                  )}
                </td>
                <td className="mono">{rupees(c.amount_excl_gst)}</td>
                <td className="mono">{rupees(c.total_incl_gst)}</td>
                <td>{c.delivery_days} days</td>
                <td className="small">{c.validity_days} days, until {when(c.expires_at)}</td>
                <td className="small">{c.payment_terms}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {canFinalise(t, userId) && (
        <div className="row tight">
          {choice !== s.recommended_quote_id && (
            <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={MAX_REASON}
              placeholder="Reason for not taking the recommended quote" aria-label="Reason" />
          )}
          <ActionButton disabled={busy || Boolean(problem)}
            onClick={() => run("finalise", { quote_id: choice, reason: reason.trim() || null })}>
            {choice === s.recommended_quote_id ? "Finalise recommended" : "Finalise this quote"}
          </ActionButton>
        </div>
      )}
      {s?.chosen_quote_id && (
        <p className="small">
          Chosen: <b className="mono">{s.chosen_vendor_code}</b> · {rupees(s.amount_excl_gst)} excl. GST
          ({rupees(s.amount_incl_gst)} incl.) · approved {rupees(s.approved_amount)}
          {s.increase_pct != null && ` · ${changeText(s.increase_pct)}`} · quote valid until {when(s.quote_expires_at)}
          {s.reason && <><br />Reason: {s.reason}</>}
        </p>
      )}
      {mine && rfq.can_go_ahead && (
        <ActionButton className="ghost" disabled={busy} onClick={() => run("go-ahead")}>Go ahead with the quotes received</ActionButton>
      )}
      {mine && s?.status === "on_hold_budget" && (
        <ActionButton className="ghost" disabled={busy} onClick={() => run("budget-recheck")}>Check budget again</ActionButton>
      )}
      <ErrorNote error={error} />
    </div>
  );
}

/** Batch P2.2: one vendor's current quote. Each value shows where it came from and the bot's check; the agent
 *  corrects a value with a reason (audited) and marks the quote complete. Vendor text never runs as instructions. */
function QuoteDetail({ t, v, onSaved, failed }) {
  const quote = v.quote;
  const editable = canEditQuote(quote);
  const [edit, setEdit] = useState(null);       // field name
  const [value, setValue] = useState("");
  const [reason, setReason] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const base = `/tickets/${t.ticket_number}/quotes/${quote.quote_id}`;

  async function run(action) {
    setBusy(true);
    setError(null);
    try {
      await action();
      setEdit(null);
      await onSaved();
    } catch (err) {
      await failed(setError)(err);
    } finally {
      setBusy(false);
    }
  }

  const saveField = (event) => {
    event.preventDefault();
    run(() => call("p2p", `${base}/fields/${edit}`, { method: "POST", json: { value: value.trim(), reason: reason.trim() } }));
  };
  const complete = () => run(() => call("p2p", `${base}/complete`, { method: "POST", json: { note: note.trim() || null } }));

  async function download(a) {
    setError(null);
    try {
      const response = await call("p2p", `/tickets/${t.ticket_number}/attachments/${a.id}`, { raw: true });
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `${t.ticket_number}-${v.vendor_code}.pdf`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err);
    }
  }

  return (
    <div className="card">
      <h4>Quote from {v.vendor_code} {v.vendor_name} · <span className={`pill ${quoteTone(quote.status)}`}>
        {quoteStatusLabel(quote.status)}</span></h4>
      <p className="muted small">
        Received {when(quote.received_at)}{quote.read_at && ` · read ${when(quote.read_at)}`}
        {quote.missing_asked_at && ` · missing details asked ${when(quote.missing_asked_at)}`}
        {v.earlier_replies > 0 && ` · replaces ${v.earlier_replies} earlier repl${v.earlier_replies === 1 ? "y" : "ies"}`}
        {quote.completed_at && ` · marked complete ${when(quote.completed_at)}`}
      </p>
      {quote.flags.map((f) => <p key={f} className="error-text small">{quoteFlagText(f)}</p>)}
      {quote.status === "reading" && <p className="muted">The bot is reading this reply; refresh in a moment.</p>}
      {quote.fields.length > 0 && (
        <table>
          <thead><tr><th>Field</th><th>Value</th><th>From</th><th>Check</th>{editable && <th />}</tr></thead>
          <tbody>
            {quote.fields.map((f) => (
              <tr key={f.field}>
                <td>{f.label}</td>
                <td className="mono">{quoteValueText(f)}</td>
                <td className="small">{quoteSourceLabel(f.source)}</td>
                <td className="small">
                  <span className={`pill ${quoteCheckTone(f.check)}`}>{quoteCheckLabel(f.check)}</span>
                  {f.reason && <div className="muted">{f.reason}</div>}
                </td>
                {editable && (
                  <td>
                    <button className="ghost small" onClick={() => { setEdit(f.field); setValue(f.value ?? ""); setReason(""); }}>
                      Correct…
                    </button>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {edit && (
        <form className="row tight" onSubmit={saveField}>
          <b className="small">{quote.fields.find((f) => f.field === edit)?.label}</b>
          <input value={value} onChange={(e) => setValue(e.target.value)} maxLength={200} aria-label="New value" />
          <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={MAX_REASON}
            placeholder="Reason (kept in the audit trail)" aria-label="Reason" />
          <button disabled={busy || !value.trim() || !reason.trim()}>Save</button>
          <button type="button" className="ghost" onClick={() => setEdit(null)}>Cancel</button>
        </form>
      )}
      {quote.attachments.map((a) => (
        <p key={a.id} className="small">
          PDF {a.file_name} · {Math.ceil(a.size_bytes / 1024)} KB{a.pages != null && ` · ${a.pages} page(s)`}
          {a.problem && ` · ${a.problem}`} · sha256 <span className="mono">{a.sha256.slice(0, 12)}…</span>{" "}
          {a.stored ? <button className="ghost small" onClick={() => download(a)}>Download</button>
            : <span className="muted">(not stored)</span>}
        </p>
      ))}
      {editable && quote.status !== "complete" && (
        <div className="row tight">
          <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={MAX_REASON}
            placeholder="Note (optional)" aria-label="Note" />
          <ActionButton disabled={busy} onClick={complete}>Mark complete</ActionButton>
        </div>
      )}
      <ErrorNote error={error} />
    </div>
  );
}

function NoteForm({ number, customer, initialType = "work", hint, onSaved, failed }) {
  const [type, setType] = useState(customer ? initialType : "work");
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
      await failed(setError)(err);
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
      {hint && <p className="muted small">{hint}</p>}
      <div className="row">
        <button disabled={busy || !body.trim()}>{busy ? "Saving…" : "Add note"}</button>
        {done && <span className="note">{done}</span>}
      </div>
      <ErrorNote error={error} />
    </form>
  );
}

function Reassign({ t, agents, onSaved, failed }) {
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
      await failed(setError)(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="card" onSubmit={save}>
      <h4>Reassign</h4>
      {reassignHint(t) && <p className="muted small">{reassignHint(t)}</p>}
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

/** P1.7: procurement sources an item that is not in the catalogue (owner decisions 25 and 26 Nov).
 *  Updates are plain notes (the form below); only these actions change the ticket: wait, not available,
 *  vendor found. */
function SourcingPanel({ t, onSaved, failed }) {
  const [vendors, setVendors] = useState([]);
  const [open, setOpen] = useState(null);           // which action's form is shown
  const [days, setDays] = useState("7");
  const [reason, setReason] = useState("");
  const [form, setForm] = useState({ vendor_code: "", unit_price: "", lead_time_days: "", item_code: "", note: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [done, setDone] = useState(null);

  useEffect(() => {
    call("p2p", "/master/vendors")
      .then((d) => setVendors((d.vendors || []).filter((v) => v.status === "active")))
      .catch(() => setVendors([]));
  }, []);

  async function act(path, json, message) {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      await call("p2p", `/tickets/${t.ticket_number}/sourcing/${path}`, { method: "POST", json });
      setDone(message);
      await onSaved();
    } catch (err) {
      await failed(setError)(err);
    } finally {
      setBusy(false);
    }
  }

  const found = vendorFoundProblem(form);
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value });
  const foundBody = () => ({
    vendor_code: form.vendor_code.trim(), unit_price: form.unit_price.replace(/,/g, "").trim(),
    lead_time_days: Number(form.lead_time_days),
    ...(form.item_code.trim() ? { item_code: form.item_code.trim() } : {}),
    ...(form.note.trim() ? { note: form.note.trim() } : {}),
  });

  return (
    <div className="card">
      <h4>Sourcing actions</h4>
      {/* P1.7 manual test fix 3: the three actions first, in one row, each with one help line */}
      <div className="row tight">
        {SOURCING_ACTIONS.map((a) => (
          <div key={a.id}>
            <button className={open === a.id ? "" : "ghost"} disabled={busy}
              onClick={() => { setOpen(open === a.id ? null : a.id); setError(null); setDone(null); }}>
              {a.label}
            </button>
            <div className="muted small">
              {a.help}
              {a.id === "wait" && t.next_due_reminder && ` Next reminder: ${when(t.next_due_reminder)}.`}
            </div>
          </div>
        ))}
      </div>

      {open === "wait" && (
        <div className="row tight">
          <input type="number" min="1" max="90" value={days} onChange={(e) => setDays(e.target.value)}
            aria-label="Wait days" style={{ width: 80 }} />
          <span className="small">days</span>
          <ActionButton disabled={busy || Boolean(waitProblem(days))}
            onClick={() => act("wait", { days: Number(days) }, "Reminders paused; the requester is told the date.")}>
            Pause reminders
          </ActionButton>
        </div>
      )}

      {open === "not-available" && (
        <>
          <textarea rows={2} maxLength={MAX_REASON} value={reason} onChange={(e) => setReason(e.target.value)}
            placeholder="Reason (the requester sees it; the ticket closes)" />
          <div className="row">
            <ActionButton disabled={busy || Boolean(rejectReasonProblem(reason))}
              onClick={() => act("not-available", { reason: reason.trim() }, "Marked not available.")}>
              Close as not available
            </ActionButton>
          </div>
        </>
      )}

      {open === "vendor-found" && (
        <>
          <div className="row tight">
            <select value={form.vendor_code} onChange={set("vendor_code")} aria-label="Vendor">
              <option value="">— active vendor —</option>
              {vendors.map((v) => <option key={v.vendor_code} value={v.vendor_code}>{v.vendor_code} {v.name}</option>)}
            </select>
            <input value={form.unit_price} onChange={set("unit_price")} placeholder="Unit price ₹ (excl. GST)" />
            <input value={form.lead_time_days} onChange={set("lead_time_days")} placeholder="Lead time (days)" />
            <input value={form.item_code} onChange={set("item_code")} placeholder="Catalogue item code (optional)" />
          </div>
          <input value={form.note} maxLength={500} onChange={set("note")} placeholder="Note (optional, internal)" />
          <div className="row">
            <ActionButton disabled={busy || Boolean(found)}
              onClick={() => act("vendor-found", foundBody(), VENDOR_FOUND_DONE)}>
              {VENDOR_FOUND_BUTTON}
            </ActionButton>
            {form.vendor_code && found && <span className="note">{found}</span>}
          </div>
        </>
      )}
      {done && <p className="note">{done}</p>}
      <ErrorNote error={error} />
    </div>
  );
}

/** P4.2: the decision traces of this request and its linked tickets (finance agents only; read only). */
function DecisionHistory({ t }) {
  const rows = decisionLines(t.decisions);
  if (!rows.length) return null;
  return (
    <details className="card">
      <summary><b>Decision history</b> <span className="muted small">({rows.length}) · who decided what, and why</span></summary>
      <table>
        <tbody>
          {rows.map((d, i) => (
            <tr key={i}>
              <td className="small">{when(d.at)}</td>
              <td className="small">{d.who}</td>
              <td className="small">{d.what}{d.reason && <div className="muted">{d.reason}</div>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </details>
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
              <td className="small">
                {h.old_status ? statusLabel(h.old_status, "staff") : "–"} → <b>{statusLabel(h.new_status, "staff")}</b>
              </td>
              <td className="small muted">{h.changed_by_type}{h.reason && ` · ${h.reason}`}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
