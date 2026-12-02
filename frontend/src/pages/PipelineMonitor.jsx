import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, call } from "../lib/api.js";
import { readStream } from "../lib/sse.js";
import {
  HOP_MS, MIN_DWELL_MS, RECONNECT_MS, TYPE_TAGS, VIEWS, addEvent, chatLayout, edgeKey, fixedLayout, fromNodes,
  nextSelection, pathLabel, planGroups, runLabel, stats, viewForRun,
} from "../lib/pipeline.js";
import ErrorNote from "../components/ErrorNote.jsx";
import GraphView from "../components/pipeline/GraphView.jsx";
import Timeline from "../components/pipeline/Timeline.jsx";

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const STATUS_TEXT = { loading: "Connecting…", live: "Live", reconnecting: "Reconnecting…", off: "Off", error: "Stopped" };
const IDLE_NOW = { step: "—", tag: "idle", type: null, text: "The dot shows where the request is right now." };

function reducedMotion() {
  try {
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

/** P5 (demo only; finance admin, data admin, finance agent): live step events of real runs, played as moving dots.
 *  Events come from any user's window through Chat's admin stream; nothing is stored, the latest 3 runs stay here. */
export default function PipelineMonitor() {
  const [shape, setShape] = useState(null);
  const [status, setStatus] = useState("loading");
  const [error, setError] = useState(null);
  const [runs, setRuns] = useState([]);
  const [selected, setSelected] = useState(null);
  const [view, setView] = useState("chat");
  const [follow, setFollow] = useState(true);
  const [canSeeFacts, setCanSeeFacts] = useState(false);
  const [playKey, setPlayKey] = useState(0);
  // what the player shows
  const [nodes, setNodes] = useState({});
  const [edges, setEdges] = useState({});
  const [rows, setRows] = useState([]);
  const [now, setNow] = useState(IDLE_NOW);
  const [summary, setSummary] = useState({ total: 0, tokens: 0, visited: 0, skipped: null });

  const runsRef = useRef([]);
  const followRef = useRef(true);
  const selectedRef = useRef(null);
  const wakeRef = useRef(() => {});
  const pathRefs = useRef({});
  const dotsRef = useRef(null);

  const layout = useMemo(
    () => (view === "chat" ? (shape ? chatLayout(shape) : null) : fixedLayout(view)),
    [view, shape],
  );
  const graph = VIEWS.find((v) => v.id === view).graph;
  const onPath = useCallback((key, el) => {
    if (el) pathRefs.current[key] = el;
    else delete pathRefs.current[key];
  }, []);

  // the selected run, always through nextSelection(): a run that dropped out of the latest 3 is never left on screen
  const choose = useCallback((id) => {
    const changed = id !== selectedRef.current;
    selectedRef.current = id;
    setSelected(id);
    if (changed && id) {
      const run = runsRef.current.find((r) => r.id === id);
      setView((current) => viewForRun(run, current));
    }
  }, []);

  useEffect(() => {
    followRef.current = follow;
    choose(nextSelection(runsRef.current, selectedRef.current, follow));   // turning follow on jumps to the newest
  }, [follow, choose]);

  // ---------------------------------------------------------------- graph + live stream
  useEffect(() => {
    call("chat", "/admin/pipeline/graph")
      .then((s) => {
        setShape(s);
        setCanSeeFacts(Boolean(s.can_see_facts));
      })
      .catch((err) => {
        if (err instanceof ApiError && err.status === 404) setStatus("off");
        else {
          setError(err);
          setStatus("error");
        }
      });
  }, []);

  const onEvent = useCallback((event) => {
    runsRef.current = addEvent(runsRef.current, event);
    setRuns(runsRef.current);
    choose(nextSelection(runsRef.current, selectedRef.current, followRef.current));
    wakeRef.current();
  }, [choose]);

  useEffect(() => {
    if (!shape) return undefined;
    let stopped = false;
    let controller = null;
    (async () => {
      while (!stopped) {
        controller = new AbortController();
        try {
          const response = await call("chat", "/admin/pipeline/stream", { raw: true, signal: controller.signal });
          setStatus("live");
          setError(null);
          await readStream(response, (msg) => {
            if (msg.type === "step") onEvent(msg);
            else if (msg.type === "ready") setCanSeeFacts(Boolean(msg.can_see_facts));
          });
        } catch (err) {
          if (stopped) return;
          if (err instanceof ApiError && err.status === 404) return setStatus("off");
          if (err instanceof ApiError && [401, 403].includes(err.status)) {
            setError(err);
            return setStatus("error");
          }
          if (err instanceof ApiError) setError(err);
        }
        if (stopped) return;
        setStatus("reconnecting");
        await wait(RECONNECT_MS);
      }
    })();
    return () => {
      stopped = true;
      controller?.abort();
    };
  }, [shape, onEvent]);

  // ---------------------------------------------------------------- the player
  useEffect(() => {
    setNodes({});
    setEdges({});
    setRows([]);
    setNow(IDLE_NOW);
    setSummary({ total: 0, tokens: 0, visited: 0, skipped: null });
    if (!selected || !layout) return undefined;
    let alive = true;
    const dots = dotsRef.current;

    const nextWake = (ms) => new Promise((resolve) => {
      const timer = setTimeout(resolve, ms);
      wakeRef.current = () => {
        clearTimeout(timer);
        resolve();
      };
    });

    const move = (key) => new Promise((resolve) => {
      const path = pathRefs.current[key];
      if (!path || !dots || reducedMotion()) {
        setTimeout(resolve, HOP_MS);
        return;
      }
      const dot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      dot.setAttribute("r", "6");
      dot.setAttribute("fill", "#EA7317");
      dots.appendChild(dot);
      const length = path.getTotalLength();
      const t0 = performance.now();
      const frame = (t) => {
        if (!alive) {
          dot.remove();
          resolve();
          return;
        }
        const k = Math.min(1, (t - t0) / HOP_MS);
        const e = k < 0.5 ? 2 * k * k : 1 - (-2 * k + 2) ** 2 / 2;
        const pt = path.getPointAtLength(length * e);
        dot.setAttribute("cx", pt.x);
        dot.setAttribute("cy", pt.y);
        if (k < 1) requestAnimationFrame(frame);
        else {
          dot.remove();
          resolve();
        }
      };
      requestAnimationFrame(frame);
    });

    const current = () => runsRef.current.find((r) => r.id === selected);

    (async () => {
      let played = 0;
      const doneOrder = [];
      while (alive) {
        const run = current();
        if (!run) return;
        const groups = planGroups(run.events, graph);
        const group = groups[played];
        if (group?.ready) {
          // 1. dots along the edges into every node of the group (parallel steps move together)
          const hops = group.nodes.flatMap((n) => fromNodes(layout, doneOrder, n.step).map((f) => edgeKey(f, n.step)));
          if (hops.length) {
            setEdges((old) => ({ ...old, ...Object.fromEntries(hops.map((k) => [k, "moving"])) }));
            await Promise.all(hops.map(move));
            if (!alive) return;
            setEdges((old) => ({ ...old, ...Object.fromEntries(hops.map((k) => [k, "taken"])) }));
          }
          // 2. the nodes run (pulse) until their "done" arrived, at least MIN_DWELL_MS
          const steps = group.nodes.map((n) => n.step);
          setNodes((old) => ({ ...old, ...Object.fromEntries(steps.map((s) => [s, { state: "running" }])) }));
          const first = steps[0];
          const type = layout.nodes[first]?.[2] ?? "code";
          setNow({ step: steps.join(" + "), tag: TYPE_TAGS[type].label, type, text: layout.desc[first] ?? "" });
          const started = performance.now();
          let fresh = group;
          while (alive) {
            fresh = planGroups(current()?.events ?? [], graph)[played] ?? group;
            if (fresh.nodes.every((n) => n.done) && performance.now() - started >= MIN_DWELL_MS) break;
            await nextWake(Math.max(50, MIN_DWELL_MS - (performance.now() - started)));
          }
          if (!alive) return;
          // 3. done: real ms on the nodes, a timeline row each
          setNodes((old) => ({ ...old, ...Object.fromEntries(fresh.nodes.map((n) => [n.step,
            { state: "done", ms: n.ms, detail: n.detail }])) }));
          setRows((old) => [...old, ...fresh.nodes.map((n) => ({ node: n, type: layout.nodes[n.step]?.[2] ?? "code" }))]);
          doneOrder.push(...fresh.nodes.map((n) => n.step));
          played += 1;
          setSummary(stats(planGroups(current().events, graph).slice(0, played), layout, false));
          continue;
        }
        if (run.finished && played >= groups.length) {
          const all = planGroups(run.events, graph);
          const s = stats(all, layout, true);
          setSummary(s);
          setNow(played === 0
            ? { ...IDLE_NOW, step: "done", tag: pathLabel(run),
              text: graph === "rag" ? "This run did not search the documents (no RAG steps)." : "No steps in this view." }
            : { step: "done", tag: pathLabel(run), type: null,
              text: `Finished in ${s.total.toLocaleString("en-IN")} ms with ${s.tokens.toLocaleString("en-IN")} model tokens.` });
          return;
        }
        await nextWake(400);
      }
    })();

    return () => {
      alive = false;
      wakeRef.current = () => {};
      if (dots) dots.replaceChildren();
    };
  }, [selected, view, playKey, layout, graph]);

  // ---------------------------------------------------------------- page
  const run = runs.find((r) => r.id === selected) ?? null;
  const viewLabel = VIEWS.find((v) => v.id === view).label;

  if (status === "off") {
    return (
      <div className="page narrow">
        <div className="card">
          <h2>Pipeline monitor</h2>
          <p className="muted">
            The pipeline monitor is off. It is a demo tool and works only when the services run with
            PIPELINE_VIEW_ENABLED=true (an owner setting).
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="page narrow pm-page">
      <div className="card">
        <div className="card-head">
          <h2>Pipeline monitor</h2>
          <span className={`pill ${status === "live" ? "ok" : status === "error" ? "bad" : "warn"}`} role="status">
            {STATUS_TEXT[status]}
          </span>
        </div>
        <p className="muted small">
          Demo only. Live steps of real runs from anyone's window: the chat graph, the RAG search inside retrieve, and
          the context layer of "Explain". Dots move at least half a second per step so you can follow them; the
          nodes show the real time. Nothing is stored: the latest 3 runs stay on this page until you close it.
        </p>
        <ErrorNote error={error} />

        <div className="pm-seg" role="group" aria-label="View">
          {VIEWS.map((v) => (
            <button key={v.id} type="button" className={view === v.id ? "on" : ""} aria-pressed={view === v.id}
              onClick={() => setView(v.id)}>{v.label}</button>
          ))}
        </div>

        <div className="pm-runs">
          {runs.length === 0 && <span className="muted small">Waiting for a run… ask ProcureMate a question in another window.</span>}
          {runs.map((r) => (
            <button key={r.id} type="button" className={r.id === selected ? "on" : ""} aria-pressed={r.id === selected}
              onClick={() => {
                followRef.current = false;     // only a run click stops following
                setFollow(false);
                choose(r.id);
              }}>▶ {runLabel(r)}</button>
          ))}
          {run && (
            <button type="button" className="secondary" onClick={() => setPlayKey((k) => k + 1)}>Replay</button>
          )}
          <label className="small pm-follow">
            <input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} /> Follow new runs
          </label>
        </div>

        <div className="pm-stats">
          <div className="pm-mc"><div className="l">Total time</div><div className="v">{summary.total.toLocaleString("en-IN")} ms</div></div>
          <div className="pm-mc"><div className="l">Steps run / skipped</div>
            <div className="v">{summary.visited} / {summary.skipped ?? "…"}</div></div>
          <div className="pm-mc"><div className="l">Model tokens</div><div className="v">{summary.tokens.toLocaleString("en-IN")}</div></div>
          <div className="pm-mc"><div className="l">Path</div><div className="v pm-path">{pathLabel(run)}</div></div>
        </div>

        {layout ? (
          <GraphView layout={layout} nodes={nodes} edges={edges} onPath={onPath} dotsRef={dotsRef}
            title={`${viewLabel}: pipeline graph`} />
        ) : (
          <p className="muted small">Loading the graph…</p>
        )}

        <div className="pm-legend">
          {Object.entries(TYPE_TAGS).map(([id, t]) => (
            <span key={id}><span className="pm-swatch" style={{ background: t.bar }} /> {t.label}</span>
          ))}
          <span className="pm-running">● running</span><span className="pm-done">● done</span>
          <span className="pm-skipped">○ skipped</span>
        </div>

        <div className="pm-now" aria-live="polite">
          <div className="small muted">Now running</div>
          <div className="pm-now-head">
            <span className="mono pm-now-step">{now.step}</span>
            <span className="pill" style={now.type ? { background: TYPE_TAGS[now.type].bg, color: TYPE_TAGS[now.type].fg,
              borderColor: "transparent" } : undefined}>{now.tag}</span>
          </div>
          <div className="small">{now.text}</div>
        </div>

        <Timeline rows={rows} graph={graph} canSeeFacts={canSeeFacts} />
      </div>
    </div>
  );
}
