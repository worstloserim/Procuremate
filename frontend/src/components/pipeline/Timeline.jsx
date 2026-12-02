import { CHECK_NAMES, TYPE_TAGS, gauge, infoText, logWidth, rrfRows } from "../../lib/pipeline.js";

function RrfTable({ detail }) {
  const rows = rrfRows(detail);
  if (!rows.length) return null;
  return (
    <div className="pm-det">
      <table>
        <thead><tr><th>Chunk (title, section)</th><th>Vector</th><th>Keyword</th><th>RRF score</th></tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}><td>{r.chunk}</td><td>{r.vector}</td><td>{r.keyword}</td><td>{r.score}</td></tr>
          ))}
        </tbody>
      </table>
      Found by both lists = higher rank. Only chunks the user's roles may read are searched; a title you may not
      read shows as "Document (no access)".
    </div>
  );
}

function Gauge({ detail }) {
  const g = gauge(detail);
  return (
    <div className="pm-det" role="img" aria-label={`best ${g.best} against the gate ${g.min}`}>
      <div className="pm-gauge">
        <div className="pm-gauge-fill" style={{ width: `${g.fill}%` }} />
        <div className="pm-gauge-gate" style={{ left: `${g.gate}%` }} />
      </div>
      <div className="pm-gauge-scale"><span>0</span><span className="pm-gate-text">gate {g.min}</span>
        <span>best {g.best}</span><span>1</span></div>
    </div>
  );
}

function Checks({ checks }) {
  if (!checks?.length) return null;
  return (
    <div className="pm-det">
      {checks.map((c) => `${CHECK_NAMES[c.name] ?? c.name}: ${c.ok ? "ok" : "FAILED"}`).join(" · ")}
    </div>
  );
}

function Facts({ detail, canSeeFacts }) {
  if (!detail?.facts) return null;
  return (
    <>
      <pre className="pm-det pm-facts">{JSON.stringify(detail.facts, null, 1)}</pre>
      {!canSeeFacts && <div className="pm-det">Values are shown only to finance admins and finance agents.</div>}
    </>
  );
}

function Rich({ row, canSeeFacts }) {
  const d = row.node.detail ?? {};
  if (row.node.step === "rrf_fusion") return <RrfTable detail={d} />;
  if (row.node.step === "evidence_check" && d.best != null) return <Gauge detail={d} />;
  if (row.node.step === "output_validate") return <Checks checks={d.checks} />;
  if (row.node.step === "facts_json") return <Facts detail={d} canSeeFacts={canSeeFacts} />;
  if (row.node.step === "vector_search" && d.top?.length) {
    return <div className="pm-det">cosine: {d.top.slice(0, 6).map((t) => `#${t.rank} ${t.cosine}`).join(" · ")}</div>;
  }
  return null;
}

/** P5: one row per finished step, log-scale bars (so 1 ms and 1,500 ms both show), real ms on the right. */
export default function Timeline({ rows, graph, canSeeFacts }) {
  const max = Math.max(1, ...rows.map((r) => r.node.ms ?? 0));
  return (
    <div className="pm-timeline">
      {rows.map((row) => (
        <div key={row.node.step}>
          <div className="pm-tl-row">
            <span className="pm-tl-name">{row.node.step}</span>
            <div className="pm-tl-track">
              <div className="pm-tl-bar" style={{ width: `${logWidth(row.node.ms, max)}%`,
                background: TYPE_TAGS[row.type]?.bar }} />
            </div>
            <span className="pm-tl-ms">{row.node.ms ?? 0} ms</span>
          </div>
          <div className="pm-tl-info">
            {infoText(graph, row.node)}
            <Rich row={row} canSeeFacts={canSeeFacts} />
          </div>
        </div>
      ))}
    </div>
  );
}
