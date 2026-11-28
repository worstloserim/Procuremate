import { useCallback, useEffect, useState } from "react";
import { call } from "../lib/api.js";
import { when } from "../lib/format.js";
import { canAddVendorReply, canReadMail, canReplyTo, quoteFlagText, replyReference, vendorReplyProblem }
  from "../lib/p2p.js";
import ErrorNote from "../components/ErrorNote.jsx";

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

  const load = useCallback(async () => {
    if (!reader) return;
    setError(null);
    try {
      setMessages((await call("p2p", "/mail/simulator/messages?limit=100")).messages);
    } catch (err) {
      setError(err);
    }
  }, [reader]);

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
            <ErrorNote error={error} />
            {messages === null && !error && <p className="muted">Loading…</p>}
            {messages?.length === 0 && <p className="empty">No emails yet.</p>}
          </div>
          {messages?.map((m) => (
            <div key={m.message_id} className="ticket">
              <button className="conv" onClick={() => setOpen(open === m.message_id ? null : m.message_id)}>
                <span>
                  {m.direction === "in" && <span className="pill info">Received</span>} <b>{m.subject}</b>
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
                  {m.flags.map((f) => <p key={f} className="error-text small">{quoteFlagText(f)}</p>)}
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

/** Batch P2.2: a simulated vendor reply. P2P matches it by the RFQ reference and checks the sender, the PDF and
 *  the bank details again; the bot then reads it (the result shows on P2P tickets > RFQ). */
function VendorReplyForm({ prefill, onSaved }) {
  const [form, setForm] = useState({ reference: prefill?.reference ?? "", from_address: prefill?.from_address ?? "",
    text: "" });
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
    data.append("reference", replyReference(form.reference));
    data.append("from_address", form.from_address.trim());
    data.append("text", form.text);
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
        PO/2026-27/00001 / RT0000012, the vendor's delivery date). Vendor text is treated as data only. Bank details
        are removed and never stored.
      </p>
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
          {done.created ? "Reply saved" : "This reply was already saved"} for {done.ticket_number} / {done.vendor_code};
          the bot reads it now. See P2P tickets &gt; {done.kind === "po_reply" ? "Purchase order" : "RFQ"}.
          {done.flags.map((f) => <span key={f} className="error-text"><br />{quoteFlagText(f)}</span>)}
        </p>
      )}
      <ErrorNote error={error} />
    </form>
  );
}
