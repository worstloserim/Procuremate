import { useEffect, useState } from "react";
import { call } from "../lib/api.js";
import ErrorNote from "../components/ErrorNote.jsx";

/** finance_admin or auditor: the retention rules in force (design section 10). */
export default function Retention() {
  const [policies, setPolicies] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    call("chat", "/admin/retention-policies").then((d) => setPolicies(d.policies)).catch(setError);
  }, []);

  return (
    <div className="page narrow">
      <div className="card">
        <h2>Retention rules</h2>
        <p className="muted small">Values come from the Chat service settings. Jobs run with scripts\run_retention.ps1.</p>
        <ErrorNote error={error} />
        {policies && (
          <table>
            <thead><tr><th>What</th><th>Rule</th><th>Setting</th></tr></thead>
            <tbody>
              {policies.map((p) => (
                <tr key={p.setting}>
                  <td><b>{p.what}</b></td>
                  <td>{p.rule}</td>
                  <td className="mono small">{p.setting} = {p.value}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
