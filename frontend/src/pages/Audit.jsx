import { Fragment, useState } from "react";
import { call } from "../lib/api.js";
import { when } from "../lib/format.js";
import { AUDIT_FILTERS, auditCsvPath, auditFilterProblem, auditPath, eventLabel, eventSummary } from "../lib/audit.js";
import ErrorNote from "../components/ErrorNote.jsx";
import ActionButton from "../components/ActionButton.jsx";

/** C2 (auditor only): read-only search of the P2P audit trail (outbox events). Payloads come masked from P2P.
 *  Nothing on this page changes anything. */
export default function Audit() {
  const [filters, setFilters] = useState({});
  const [result, setResult] = useState(null);
  const [names, setNames] = useState({});
  const [open, setOpen] = useState(null);
  const [error, setError] = useState(null);
  const problem = auditFilterProblem(filters);

  async function search(beforeId = null) {
    setError(null);
    try {
      const page = await call("p2p", auditPath(filters, { beforeId }));
      setNames((old) => ({ ...(beforeId ? old : {}), ...page.names }));
      setResult((old) => ({ events: [...(beforeId && old ? old.events : []), ...page.events],
                            next: page.next_before_id }));
    } catch (err) {
      setError(err);
    }
  }

  async function exportCsv() {
    setError(null);
    try {
      const response = await call("p2p", auditCsvPath(filters), { raw: true });
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = "p2p_audit_events.csv";
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err);
    }
  }

  return (
    <div className="page">
      <div className="card">
        <h2>Audit trail</h2>
        <p className="muted small">
          Read-only search of every P2P event (newest first). Personal data is masked. A ticket finds its whole
          family (request, procurement, finance tracking and exception tickets). Export: at most 10,000 rows.
        </p>
        <form className="grid-form" onSubmit={(e) => { e.preventDefault(); if (!problem) search(); }}>
          {AUDIT_FILTERS.map(([key, label]) => (
            <label key={key}>{label}
              <input type={key.startsWith("date_") ? "date" : "text"} value={filters[key] ?? ""} maxLength={200}
                onChange={(e) => setFilters({ ...filters, [key]: e.target.value })} />
            </label>
          ))}
          <div className="row">
            <button type="submit" disabled={Boolean(problem)}>Search</button>
            <ActionButton className="secondary" disabled={Boolean(problem)} onClick={exportCsv}>Export CSV</ActionButton>
            <button type="button" className="ghost small" onClick={() => { setFilters({}); setResult(null); }}>Clear</button>
          </div>
        </form>
        {problem && <p className="error-text small">{problem}</p>}
        <ErrorNote error={error} />
      </div>
      {result && (
        <div className="card">
          {result.events.length === 0 && <p className="empty">No events match.</p>}
          {result.events.length > 0 && (
            <div className="table-scroll">
              <table>
                <thead><tr><th>When</th><th>Event</th><th>Ticket</th><th>Details</th></tr></thead>
                <tbody>
                  {result.events.map((e) => (
                    <Fragment key={e.id}>
                      <tr className="clickable" onClick={() => setOpen(open === e.id ? null : e.id)}>
                        <td className="small">{when(e.occurred_at)}</td>
                        <td>{eventLabel(e.event_type)}</td>
                        <td className="mono">{e.ticket_number ?? "–"}</td>
                        <td className="small">{eventSummary(e, names)}</td>
                      </tr>
                      {open === e.id && (
                        <tr>
                          <td colSpan={4}>
                            <pre className="small" style={{ whiteSpace: "pre-wrap" }}>
                              {e.event_type} · request {e.request_id ?? "–"}{"\n"}
                              {JSON.stringify(e.payload, null, 2)}
                            </pre>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {result.next && <button className="ghost small" onClick={() => search(result.next)}>Load more</button>}
        </div>
      )}
    </div>
  );
}
