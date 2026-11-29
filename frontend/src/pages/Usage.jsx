import { useEffect, useState } from "react";
import { call } from "../lib/api.js";
import ErrorNote from "../components/ErrorNote.jsx";
import { COLUMNS, cell, grandTotals, periodQuery, priceNote, stepLabel, tableRows, toCsv } from "../lib/usage.js";

const PERIODS = [["today", "Today"], ["month", "This month"], ["range", "Date range"], ["all", "All time"]];
const GROUPS = [["service", "By service"], ["step", "By step"], ["model", "By model"], ["day", "By day"]];

function todayUtc() {
  return new Date().toISOString().slice(0, 10);
}

/** C0 (finance admin, data admin): exact token usage and cost from llm_usage (Chat and Knowledge). */
export default function Usage() {
  const today = todayUtc();
  const [kind, setKind] = useState("today");
  const [from, setFrom] = useState(today);
  const [to, setTo] = useState(today);
  const [group, setGroup] = useState("service");
  const [report, setReport] = useState(null);
  const [error, setError] = useState(null);

  function load() {
    setError(null);
    call("chat", `/admin/usage${periodQuery(kind, today, from, to)}`).then(setReport).catch(setError);
  }
  useEffect(load, [kind]); // eslint-disable-line react-hooks/exhaustive-deps

  function exportCsv() {
    const blob = new Blob([toCsv(report)], { type: "text/csv" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `usage_${report.from}_${report.to}.csv`;
    link.click();
    URL.revokeObjectURL(link.href);
  }

  const totals = grandTotals(report);
  const note = priceNote(report);
  const labelKeys = { service: ["service"], step: ["service", "step"], model: ["service", "provider", "model"],
                      day: ["service", "day"] }[group];
  return (
    <div className="page">
      <div className="card">
        <h2>Usage &amp; cost</h2>
        <p className="muted small">
          Exact numbers from the llm_usage tables of Chat and Knowledge (only what the provider returned, never
          estimated). Days are UTC. Fallbacks = calls answered by a later model after a failed attempt in the same
          request (background calls without a request id are not counted).
        </p>
        <div className="row">
          {PERIODS.map(([id, label]) => (
            <button key={id} type="button" className={kind === id ? "" : "secondary"} onClick={() => setKind(id)}>
              {label}
            </button>
          ))}
        </div>
        {kind === "range" && (
          <div className="row">
            <label>From <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
            <label>To <input type="date" value={to} onChange={(e) => setTo(e.target.value)} /></label>
            <button type="button" onClick={load}>Show</button>
          </div>
        )}
        <ErrorNote error={error} />
        {note && <p className="error">{note}</p>}
        {report && report.knowledge === "unavailable" && (
          <p className="muted small">Knowledge did not answer: its embedding numbers are not included.</p>
        )}
        {report && (
          <>
            <p className="small">
              {report.from} to {report.to}: <b>{cell("calls", totals.calls)}</b> calls,{" "}
              <b>{cell("total_tokens", totals.total_tokens)}</b> tokens, cost <b>{cell("cost_inr", totals.cost_inr)}</b>,
              saved by the cache <b>{cell("cost_saved_inr", totals.cost_saved_inr)}</b>.
            </p>
            <div className="row">
              {GROUPS.map(([id, label]) => (
                <button key={id} type="button" className={group === id ? "" : "secondary"} onClick={() => setGroup(id)}>
                  {label}
                </button>
              ))}
              <button type="button" className="secondary" onClick={exportCsv}>Export CSV</button>
            </div>
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    {labelKeys.map((k) => <th key={k}>{k}</th>)}
                    {COLUMNS.map(([k, label]) => <th key={k}>{label}</th>)}
                  </tr>
                </thead>
                <tbody>
                  {tableRows(report, group).map((row, i) => (
                    <tr key={i}>
                      {labelKeys.map((k) => <td key={k}>{k === "step" ? stepLabel(row[k]) : row[k]}</td>)}
                      {COLUMNS.map(([k]) => <td key={k} className="num">{cell(k, row[k])}</td>)}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
