import { NODE_H, TYPE_TAGS, edgeKey, nodeLabel, pathD } from "../../lib/pipeline.js";

// Node colours from the design mock (C:\pm_design): idle white, running light orange, done warm white.
const NODE_STYLE = {
  idle: { fill: "#FFFFFF", stroke: "#E7DFD3", text: "#6B5E4E" },
  running: { fill: "#FFE4C7", stroke: "#EA7317", text: "#7C2D12" },
  done: { fill: "#FFF7ED", stroke: "#F0A050", text: "#7C2D12" },
};
const EDGE_STYLE = {
  idle: { stroke: "#E7DFD3", width: 1.2 },
  moving: { stroke: "#EA7317", width: 2.5 },
  taken: { stroke: "#F5A35C", width: 2 },
};

/** P5: the pipeline graph as plain SVG. Dots are drawn by the page into dotsRef (requestAnimationFrame). */
export default function GraphView({ layout, nodes, edges, onPath, dotsRef, title }) {
  const W = layout.w;
  return (
    <svg className="pm-graph" viewBox={`0 0 680 ${layout.h}`} width="100%" role="img" aria-label={title}>
      <title>{title}</title>
      <desc>Nodes and edges of the selected pipeline; a moving dot shows where the request is.</desc>
      <g fill="none">
        {layout.edges.map((e) => {
          const key = edgeKey(e.source, e.target);
          const s = EDGE_STYLE[edges[key] ?? "idle"];
          return (
            <path key={key} ref={(el) => onPath(key, el)} d={pathD(layout, e.source, e.target, e.side)}
              stroke={s.stroke} strokeWidth={s.width} strokeDasharray={e.dashed && !edges[key] ? "4 4" : undefined} />
          );
        })}
      </g>
      <g>
        {Object.entries(layout.nodes).map(([id, [x, y, type]]) => {
          const n = nodes[id] ?? { state: "idle" };
          const st = NODE_STYLE[n.state] ?? NODE_STYLE.idle;
          const sub = n.state === "running" ? "running…" : n.state === "done" ? `${n.ms ?? 0} ms` : "";
          return (
            <g key={id}>
              {n.state === "running" && (
                <rect className="pm-ring" x={x - W / 2 - 4} y={y - NODE_H / 2 - 4} width={W + 8} height={NODE_H + 8}
                  rx="8" fill="none" stroke="#EA7317" strokeWidth="2" />
              )}
              <rect x={x - W / 2} y={y - NODE_H / 2} width={W} height={NODE_H} rx="6" fill={st.fill}
                stroke={st.stroke} strokeWidth="1" />
              <rect x={x - W / 2} y={y - NODE_H / 2} width="4" height={NODE_H} fill={TYPE_TAGS[type]?.bar} />
              <text x={x + 2} y={y - 5} textAnchor="middle" dominantBaseline="central" className="pm-node-label"
                fill={st.text}>{nodeLabel(layout.id, id, n.detail)}</text>
              <text x={x + 2} y={y + 10} textAnchor="middle" dominantBaseline="central" className="pm-node-sub"
                fill={st.text}>{sub}</text>
            </g>
          );
        })}
      </g>
      <g ref={dotsRef} />
    </svg>
  );
}
