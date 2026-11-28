import { useCallback, useEffect, useState } from "react";
import { call } from "../lib/api.js";
import { when } from "../lib/format.js";
import {
  MAX_REASON, approvalAmountText, approvalLabel, approvalTone, canDecide, rejectReasonProblem, round2Lines,
} from "../lib/p2p.js";
import ErrorNote from "../components/ErrorNote.jsx";
import ActionButton from "../components/ActionButton.jsx";
import TicketSearch from "../components/TicketSearch.jsx";
import { hashFor } from "../lib/router.js";
import { SEARCH_DOWN_TEXT, notFoundText } from "../lib/search.js";

/** Partner: approve or reject purchase requests on the projects they own (docs/P2P_DESIGN.md sections 4 stage 5,
 *  8, 12). A partner's own request on their own project appears here too, marked self-approval.
 *  P2P checks everything again at the click: role, owner, and that the partner is still active (Identity). */
/** U1: the partner's own approvals of one ticket, pending first, then decided (P2P keeps the scope). */
async function approvalsOf(number) {
  const enc = encodeURIComponent(number);
  const pending = (await call("p2p", `/approvals?state=pending&number=${enc}`)).approvals;
  if (pending.length) return pending;
  return (await call("p2p", `/approvals?state=decided&number=${enc}`)).approvals;
}

export default function Approvals({ ticket = null, go }) {
  const [state, setState] = useState("pending");
  const [approvals, setApprovals] = useState(null);
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setApprovals(ticket ? await approvalsOf(ticket) : (await call("p2p", `/approvals?state=${state}`)).approvals);
    } catch (err) {
      setError(err);
    }
  }, [state, ticket]);

  useEffect(() => {
    setApprovals(null);
    load();
  }, [load]);

  async function find(number) {
    try {
      const found = await approvalsOf(number);
      if (!found.length) return notFoundText(number);
      go("approvals", found[0].ticket_number);
      return null;
    } catch {
      return SEARCH_DOWN_TEXT;
    }
  }

  return (
    <div className="page narrow">
      <div className="card">
        <div className="card-head">
          <h2>{ticket ? `Approval for ${ticket}` : "Approvals"}</h2>
          <button className="ghost small" onClick={load}>Refresh</button>
        </div>
        <p className="muted small">
          Purchase requests charged to projects you own. A rejection needs a reason, which is shared with the
          requester. Without a decision a request closes on day 3.
        </p>
        <TicketSearch onFind={find} label="Find an approval by ticket number" />
        {ticket ? (
          <p className="small"><a href={hashFor("approvals")}>Show all approvals</a></p>
        ) : (
          <div className="row subtabs" role="tablist" aria-label="Approvals">
            <button role="tab" aria-selected={state === "pending"} className={`tab ${state === "pending" ? "on" : ""}`}
              onClick={() => setState("pending")}>Pending</button>
            <button role="tab" aria-selected={state === "decided"} className={`tab ${state === "decided" ? "on" : ""}`}
              onClick={() => setState("decided")}>Decided</button>
          </div>
        )}
        <ErrorNote error={error} />
        {approvals === null && !error && <p className="muted">Loading…</p>}
        {approvals?.length === 0 && (
          <p className="empty">
            {ticket ? notFoundText(ticket) : state === "pending" ? "Nothing waits for your approval." : "No decisions yet."}
          </p>
        )}
      </div>
      {approvals?.map((a) => <ApprovalCard key={`${a.ticket_number}-${a.round}`} a={a} onDone={load} />)}
    </div>
  );
}

function ApprovalCard({ a, onDone }) {
  const [reason, setReason] = useState("");
  const [rejecting, setRejecting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const problem = rejectReasonProblem(reason);

  async function decide(decision) {
    setBusy(true);
    setError(null);
    try {
      await call("p2p", `/approvals/${a.ticket_number}/${decision}`, {
        method: "POST", json: decision === "reject" ? { reason: reason.trim() } : undefined,
      });
      await onDone();
    } catch (err) {
      setError(err);
      if (err?.code === "approval_exception") await onDone();   // the card now shows "on hold"
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="ticket">
      <div className="ticket-head">
        <b className="mono">{a.ticket_number}</b>
        <span className={`pill ${approvalTone(a.approval_status)}`}>{approvalLabel(a.approval_status)}</span>
        {a.self_approval && <span className="pill info">Self-approval</span>}
        {a.on_hold && <span className="pill bad">On hold: project owner must be fixed</span>}
      </div>
      <div>{a.quantity} {a.unit} · <b>{a.item_name}</b> <span className="muted small mono">{a.item_code}</span></div>
      <div className="muted small">
        {approvalAmountText(a)} · project {a.project_code} / task {a.task_code} · need by {a.need_by}
      </div>
      <div className="muted small">
        Requested by {a.self_approval ? "you" : a.requester_name ?? "–"} · sent {when(a.sent_at)}
        {a.decided_at && ` · decided ${when(a.decided_at)}`}
      </div>
      {a.reason && <div className="small">Reason: {a.reason}</div>}
      {a.round2 && (
        <div className="note small">
          {round2Lines(a.round2).map((line) => <div key={line}>{line}</div>)}
        </div>
      )}

      {canDecide(a) && !a.on_hold && (
        <div className="row">
          <ActionButton disabled={busy} onClick={() => decide("approve")}>
            {a.self_approval ? "Approve (self-approval)" : "Approve"}
          </ActionButton>
          {!rejecting && <button className="ghost" disabled={busy} onClick={() => setRejecting(true)}>Reject…</button>}
        </div>
      )}
      {canDecide(a) && !a.on_hold && rejecting && (
        <div>
          <textarea rows={2} maxLength={MAX_REASON} value={reason} onChange={(e) => setReason(e.target.value)}
            placeholder="Reason for the rejection (the requester sees it)" />
          <div className="row">
            <ActionButton disabled={busy || Boolean(problem)} onClick={() => decide("reject")}>Reject</ActionButton>
            <button className="ghost" disabled={busy} onClick={() => { setRejecting(false); setReason(""); }}>
              Cancel
            </button>
            {reason && problem && <span className="note">{problem}</span>}
          </div>
        </div>
      )}
      <ErrorNote error={error} />
    </div>
  );
}
