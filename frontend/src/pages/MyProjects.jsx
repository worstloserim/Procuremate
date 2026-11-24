import { useCallback, useEffect, useState } from "react";
import { call } from "../lib/api.js";
import ErrorNote from "../components/ErrorNote.jsx";

/** Partner: only my own projects with their task codes (docs/P2P_DESIGN.md section 8). No budget (Q1). */
export default function MyProjects() {
  const [projects, setProjects] = useState(null);
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setProjects((await call("p2p", "/my/projects")).projects);
    } catch (err) {
      setError(err);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div className="page narrow">
      <div className="card">
        <div className="card-head">
          <h2>My projects</h2>
          <button className="ghost small" onClick={load}>Refresh</button>
        </div>
        <p className="muted small">Projects you own as the partner. Requesters use these project and task codes.</p>
        <ErrorNote error={error} />
        <table>
          <thead><tr><th>Project</th><th>Status</th><th>Task codes</th></tr></thead>
          <tbody>
            {projects === null && !error && <tr><td colSpan={3} className="muted">Loading…</td></tr>}
            {projects?.length === 0 && <tr><td colSpan={3} className="muted">No projects are set up under you yet.</td></tr>}
            {projects?.map((p) => (
              <tr key={p.project_code}>
                <td><b>{p.project_code}</b><div className="muted small">{p.name}</div></td>
                <td><span className={`pill ${p.status}`}>{p.status}</span></td>
                <td>
                  {p.tasks.length === 0 && <span className="muted small">No tasks yet</span>}
                  {p.tasks.map((t) => (
                    <div key={t.task_code} className="small">
                      <b className="mono">{t.task_code}</b> · {t.name}
                      {t.status !== "active" && <span className={`pill ${t.status}`}> {t.status}</span>}
                    </div>
                  ))}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
