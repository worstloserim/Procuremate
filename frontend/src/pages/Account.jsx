import { useEffect, useState } from "react";
import { call } from "../lib/api.js";
import { ROLE_NAMES } from "../lib/roles.js";
import { when } from "../lib/format.js";
import ErrorNote from "../components/ErrorNote.jsx";

/** The signed-in user's own profile, from Identity /users/me. */
export default function Account() {
  const [me, setMe] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    call("identity", "/users/me").then(setMe).catch(setError);
  }, []);

  return (
    <div className="page narrow">
      <div className="card">
        <h2>My account</h2>
        <ErrorNote error={error} />
        {me && (
          <dl className="facts">
            <dt>Name</dt><dd>{me.full_name}</dd>
            <dt>Email</dt><dd>{me.email}</dd>
            <dt>Department</dt><dd>{me.department || "–"}</dd>
            <dt>Job title</dt><dd>{me.job_title || "–"}</dd>
            <dt>Roles</dt>
            <dd>
              {me.roles.map((r) => (
                <div key={r.role}>
                  {ROLE_NAMES[r.role] ?? r.role}
                  <span className="muted small"> · since {when(r.assigned_at)}{r.expires_at && ` · until ${when(r.expires_at)}`}</span>
                </div>
              ))}
            </dd>
          </dl>
        )}
        <p className="muted small">The assistant answers only from finance documents shared with these roles.</p>
      </div>
    </div>
  );
}
