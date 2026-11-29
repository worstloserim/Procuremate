import { useCallback, useEffect, useState } from "react";
import { call } from "../lib/api.js";
import { when } from "../lib/format.js";
import { REPLY_KINDS, canAddVendorReply, canDismissMail, canReadMail, mailSearchPath, canReplyTo, isUnmatched, mailFlagText, replyReference,
  savedReplyPlace,
  savedReplyRef, vendorReplyProblem }
  from "../lib/p2p.js";
import ErrorNote from "../components/ErrorNote.jsx";
import ActionButton from "../components/ActionButton.jsx";

/** Inbox of the P2P mail simulator (MAIL_MODE=simulator; owner decision Q3, 25 Nov): what P2P "sent", newest first.
 *  Batch P2.2: finance agents and procurement add a simulated vendor reply to an RFQ (text and/or one PDF).
 *  Procurement sees only the form (the inbox is for finance agents and admins). Nothing leaves the machine. */
export default function MailSimulator({ user }) {
  const reader = canReadMail(user.roles);
  const writer = canAddVendorReply(user.roles);
  const [messages, setMessages] = useState(null);
  const [open, setOpen] = useState(null);
  const [error, setError] = useState(null);
  const [prefill, setPrefill] = useState(null);
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");

  const load = useCallback(async () => {
    if (!reader) return;
    setError(null);
    try {
      setMessages((await call("p2p", mailSearchPath(query))).messages);
    } catch (err) {
      setError(err);
    }
  }, [reader, query]);

  useEffect(() => {
    load();
  }, [load]);

  function replyTo(m) {
    setPrefill({ reference: replyReference(m.subject), from_address: m.to[0] ?? "", key: m.message_id });
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  return (
    <div className="page narrow">
      {writer && <VendorReplyForm key={prefill?.key ?? "new"} prefill={prefill} onSaved={load} />}
      {reader && (
        <>
          <div className="card">
            <div className="card-head">
              <h2>Mail simulator</h2>
              <button className="ghost small" onClick={load}>Refresh</button>
            </div>
            <p className="muted small">Emails P2P would send and receive through Outlook. They are not really sent.</p>
            <form className="row" onSubmit={(e) => { e.preventDefault(); setQuery(search); }}>
              <input type="search" value={search} onChange={(e) => setSearch(e.target.value)} maxLength={100}
                     placeholder="Search subject, ticket (RT…) or PO number" aria-label="Search emails" />
              <button type="submit">Search</button>
              {query && <button type="button" className="ghost small" onClick={() => { setSearch(""); setQuery(""); }}>Clear</button>}
            </form>
            <ErrorNote error={error} />
            {messages === null && !error && <p className="muted">Loading…</p>}
            {messages?.length === 0 && <p className="empty">No emails yet.</p>}
          </div>
          {messages?.map((m) => (
            <div key={m.message_id} className="ticket">
              <button className="conv" onClick={() => setOpen(open === m.message_id ? null : m.message_id)}>
                <span>
                  {m.direction === "in" && <span className="pill info">Received</span>}
                  {isUnmatched(m) && <span className="pill bad">Not attached to a PO</span>}
                  {m.dismissed && <span className="pill">Dismissed</span>} <b>{m.subject}</b>
                </span>
                <small>
                  {m.kind} · {m.direction === "in" ? `from ${m.from ?? "–"}` : `to ${m.to.join(", ") || "–"}`}
                  {m.cc.length > 0 && ` · cc ${m.cc.join(", ")}`} · {when(m.created_at)}
                </small>
              </button>
              {open === m.message_id && (
                <>
                  <pre className="small" style={{ whiteSpace: "pre-wrap" }}>
                    From: {m.from ?? "(mailbox not set)"}{"\n"}Ticket: {m.ticket_number ?? "–"} · status {m.status}
                    {m.attachments.length > 0 && `\nAttachments: ${m.attachments.map((a) =>
                      `${a.file_name}${a.stored ? "" : " (not stored)"}${a.problem ? ` (${a.problem})` : ""}`).join(", ")}`}
                    {"\n\n"}{m.body}
                  </pre>
                  {m.flags.map((f) => <p key={f} className="error-text small">{mailFlagText(f, m)}</p>)}
                  {m.dismissed && <p className="muted small">Dismissed: {m.dismiss_reason}</p>}
                  {canDismissMail(user.roles, m) && <DismissMail message={m} onSaved={load} />}
                  {writer && canReplyTo(m) && (
                    <button className="ghost small" onClick={() => replyTo(m)}>Add vendor reply…</button>
                  )}
                </>
              )}
            </div>
          ))}
        </>
      )}
    </div>
  );
}

/** C1: dismiss a received email that belongs to no ticket, with a reason (kept in the audit trail). */
function DismissMail({ message, onSaved }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [error, setError] = useState(null);
  if (!open) return <button className="ghost small" onClick={() => setOpen(true)}>Dismiss…</button>;
  async function send() {
    setError(null);
    try {
      await call("p2p", `/mail/simulator/messages/${message.id}/dismiss`, { method: "POST", json: { reason } });
      onSaved();
    } catch (err) {
      setError(err);
    }
  }
  return (
    <div className="row">
      <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500}
             placeholder="Reason (kept in the audit trail)" aria-label="Reason" />
      <ActionButton onClick={send} disabled={!reason.trim()}>Dismiss</ActionButton>
      <button className="ghost small" onClick={() => setOpen(false)}>Cancel</button>
      <ErrorNote error={error} />
    </div>
  );
}

/** Batch P2.2: a simulated vendor reply. P2P matches it by the RFQ reference and checks the sender, the PDF and
 *  the bank details again; the bot then reads it (the result shows on P2P tickets > RFQ). */
function VendorReplyForm({ prefill, onSaved }) {
  const [form, setForm] = useState({ reference: prefill?.reference ?? "", from_address: prefill?.from_address ?? "",
    text: "", kind: "" });
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [done, setDone] = useState(null);
  const problem = vendorReplyProblem(form, file);
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value });

  async function save(event) {
    event.preventDefault();
    if (problem) return;
    setBusy(true);
    setError(null);
    setDone(null);
    const data = new FormData();
    // P3.1: a delivery + invoice email keeps its reference as typed: P2P never guesses a PO from an unknown one
    data.append("reference", form.kind === "delivery_invoice" ? form.reference.trim() : replyReference(form.reference));
    data.append("from_address", form.from_address.trim());
    data.append("text", form.text);
    if (form.kind) data.append("kind", form.kind);
    if (file) data.append("pdf", file);
    try {
      const result = await call("p2p", "/mail/simulator/vendor-replies", { method: "POST", form: data });
      setDone(result);
      setForm({ ...form, text: "" });
      setFile(null);
      event.target.reset?.();
      await onSaved();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="card" onSubmit={save}>
      <h2>Add a vendor reply</h2>
      <p className="muted small">
        Simulates a vendor answering an RFQ email (reference RT0000012 / V0003) or a purchase order email (reference
        PO/2026-27/00001 / RT0000012, the vendor's delivery date), or saying the item is delivered with the invoice
        (Reply type "Delivered, invoice attached"). Vendor text is treated as data only. Bank details are removed
        from the text; an invoice PDF is kept for finance agents only.
      </p>
      <div className="row tight">
        <select value={form.kind} onChange={set("kind")} aria-label="Reply type">
          {REPLY_KINDS.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
        </select>
      </div>
      <div className="row tight">
        <input value={form.reference} onChange={set("reference")}
          placeholder="Reference: RT0000012 / V0003 or PO/2026-27/00001 / RT0000012"
          aria-label="Reference" maxLength={80} />
        <input value={form.from_address} onChange={set("from_address")} placeholder="From: the vendor's email"
          aria-label="From" maxLength={254} />
      </div>
      <textarea rows={6} maxLength={50000} value={form.text} onChange={set("text")}
        placeholder="Paste the vendor's email text" aria-label="Email text" />
      <div className="row tight">
        <input type="file" accept=".pdf,application/pdf" aria-label="Quote PDF"
          onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        <button disabled={busy || Boolean(problem)}>{busy ? "Saving…" : "Add reply"}</button>
      </div>
      {problem && (form.reference || form.text || file) && <p className="muted small">{problem}</p>}
      {done && (
        <p className="note">
          {done.created ? "Reply saved" : "This reply was already saved"} for {savedReplyRef(done)};
          {done.invoice_status === "unmatched" ? " it was not attached to any purchase order; the finance agents are told."
            : " the bot reads it now."} See P2P tickets &gt; {savedReplyPlace(done)}.
          {done.flags.map((f) => <span key={f} className="error-text"><br />{mailFlagText(f, done)}</span>)}
        </p>
      )}
      <ErrorNote error={error} />
    </form>
  );
}
