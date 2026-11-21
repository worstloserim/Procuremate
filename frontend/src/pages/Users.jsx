import { useCallback, useEffect, useState } from "react";
import { call } from "../lib/api.js";
import { ALL_ROLES, ROLE_NAMES } from "../lib/roles.js";
import { when } from "../lib/format.js";
import ErrorNote from "../components/ErrorNote.jsx";
import RolePicker from "../components/RolePicker.jsx";

/** finance_admin: users and roles (design section 4, /admin/users). */
export default function Users({ user }) {
  const [people, setPeople] = useState([]);
  const [error, setError] = useState(null);
  const [note, setNote] = useState(null);

  const load = useCallback(async () => {
    try {
      setPeople((await call("identity", "/admin/users")).users);
    } catch (err) {
      setError(err);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  async function run(action, message) {
    setError(null);
    setNote(null);
    try {
      await action();
      setNote(message);
      await load();
      return true;
    } catch (err) {
      setError(err);
      return false;
    }
  }

  return (
    <div className="page two-col">
      <CreateUser onCreate={(body) =>
        run(() => call("identity", "/admin/users", { method: "POST", json: body }), `User ${body.email} created.`)} />
      <div className="card">
        <div className="card-head">
          <h2>Users</h2>
          <button className="ghost small" onClick={load}>Refresh</button>
        </div>
        <ErrorNote error={error} />
        {note && <div className="note">{note}</div>}
        <table>
          <thead>
            <tr><th>User</th><th>Status</th><th>Roles</th><th>Last login</th><th /></tr>
          </thead>
          <tbody>
            {people.map((p) => <UserRow key={p.id} person={p} isMe={p.id === user.id} run={run} />)}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function UserRow({ person, isMe, run }) {
  const [grant, setGrant] = useState("");
  const [expires, setExpires] = useState("");
  const held = person.roles.map((r) => r.role);
  const grantable = ALL_ROLES.filter((r) => !held.includes(r));
  const base = `/admin/users/${person.id}`;

  async function grantRole() {
    const expires_at = expires ? new Date(`${expires}T23:59:59`).toISOString() : null; // end of that day
    const ok = await run(() => call("identity", `${base}/roles`, { method: "POST", json: { role: grant, expires_at } }),
      `${ROLE_NAMES[grant]} given to ${person.email}.`);
    if (ok) {
      setGrant("");
      setExpires("");
    }
  }

  function revoke(role) {
    if (!window.confirm(`Remove ${role} from ${person.email}?`)) return;
    run(() => call("identity", `${base}/roles/${role}`, { method: "DELETE" }), `${role} removed from ${person.email}.`);
  }

  function setActive(active) {
    if (!active && !window.confirm(`Disable ${person.email}? Their sign-in sessions end.`)) return;
    run(() => call("identity", `${base}/${active ? "enable" : "disable"}`, { method: "POST" }),
      `${person.email} ${active ? "enabled" : "disabled"}.`);
  }

  return (
    <tr>
      <td>
        <b>{person.full_name}</b>
        <div className="muted small">{person.email}{person.department && ` · ${person.department}`}</div>
      </td>
      <td>
        <span className={`pill ${person.is_active ? "ok" : "bad"}`}>{person.is_active ? "active" : "disabled"}</span>
        {person.locked && <span className="pill warn">lock set</span>}
      </td>
      <td>
        {person.roles.map((r) => (
          <span key={r.role} className="role">
            {r.role}{r.expires_at && <small> until {new Date(r.expires_at).toLocaleDateString()}</small>}
            <button type="button" className="x" title="Remove role" onClick={() => revoke(r.role)}>×</button>
          </span>
        ))}
        {grantable.length > 0 && (
          <div className="row tight">
            <select value={grant} onChange={(e) => setGrant(e.target.value)} aria-label="Role to give">
              <option value="">Give role…</option>
              {grantable.map((r) => <option key={r} value={r}>{ROLE_NAMES[r]}</option>)}
            </select>
            <input type="date" value={expires} onChange={(e) => setExpires(e.target.value)} title="Optional end date" />
            <button type="button" className="small" disabled={!grant} onClick={grantRole}>Give</button>
          </div>
        )}
      </td>
      <td className="small">{person.last_login_at ? when(person.last_login_at) : "never"}</td>
      <td>
        {isMe ? <span className="muted small">you</span> : (
          <button className="ghost small" onClick={() => setActive(!person.is_active)}>
            {person.is_active ? "Disable" : "Enable"}
          </button>
        )}
      </td>
    </tr>
  );
}

const EMPTY = { email: "", full_name: "", password: "", department: "", job_title: "" };

function CreateUser({ onCreate }) {
  const [form, setForm] = useState(EMPTY);
  const [roles, setRoles] = useState(["employee"]);
  const [busy, setBusy] = useState(false);
  const set = (key) => (e) => setForm((f) => ({ ...f, [key]: e.target.value }));

  async function submit(event) {
    event.preventDefault();
    setBusy(true);
    const body = { ...form, roles, department: form.department || null, job_title: form.job_title || null };
    if (await onCreate(body)) {
      setForm(EMPTY);
      setRoles(["employee"]);
    }
    setBusy(false);
  }

  return (
    <form className="card" onSubmit={submit}>
      <h2>New user</h2>
      <label htmlFor="u-email">Work email</label>
      <input id="u-email" type="email" required value={form.email} onChange={set("email")} />
      <label htmlFor="u-name">Full name</label>
      <input id="u-name" required value={form.full_name} onChange={set("full_name")} />
      <label htmlFor="u-pass">First password (at least 12 characters)</label>
      <input id="u-pass" type="password" autoComplete="new-password" required minLength={12}
        value={form.password} onChange={set("password")} />
      <label htmlFor="u-dept">Department</label>
      <input id="u-dept" value={form.department} onChange={set("department")} />
      <label htmlFor="u-job">Job title</label>
      <input id="u-job" value={form.job_title} onChange={set("job_title")} />
      <label>Roles</label>
      <RolePicker value={roles} onChange={setRoles} />
      <button className="wide" disabled={busy || roles.length === 0}>{busy ? "Creating…" : "Create user"}</button>
    </form>
  );
}
