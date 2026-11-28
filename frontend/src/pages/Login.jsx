import { useState } from "react";
import { login } from "../lib/api.js";
import { ADMIN_CHOICES } from "../lib/roles.js";
import ErrorNote from "../components/ErrorNote.jsx";
import { Logo } from "../components/Icon.jsx";
import { PRODUCT, TAGLINE } from "../lib/nav.js";

/**
 * One login page with "Login as User" and "Login as Admin" (P2P_DESIGN section 8).
 * The choice only picks the first screen (onChoice). Access always comes from the roles in the token.
 */
export default function Login({ onChoice = () => {} }) {
  const [mode, setMode] = useState("user");
  const [adminChoice, setAdminChoice] = useState(ADMIN_CHOICES[0].id);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  async function submit(event) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    onChoice(mode === "user" ? "user" : adminChoice);
    try {
      await login(email.trim(), password); // App switches to the main screen by itself
    } catch (err) {
      setError(err.status ? err : new Error("Identity service is not reachable."));
      setPassword("");
      setBusy(false);
    }
  }

  return (
    <form className="login card" onSubmit={submit}>
      <div className="brand big"><Logo size={36} /> <span className="brand-name">{PRODUCT}</span></div>
      <p className="muted">{TAGLINE}. Answers come only from finance documents your roles can read.</p>
      <div className="row" role="tablist">
        <button type="button" role="tab" aria-selected={mode === "user"}
          className={`tab ${mode === "user" ? "on" : ""}`} onClick={() => setMode("user")}>Login as User</button>
        <button type="button" role="tab" aria-selected={mode === "admin"}
          className={`tab ${mode === "admin" ? "on" : ""}`} onClick={() => setMode("admin")}>Login as Admin</button>
      </div>
      {mode === "admin" && (
        <fieldset className="role-picker" aria-label="Admin area">
          {ADMIN_CHOICES.map((choice) => (
            <label key={choice.id}>
              <input type="radio" name="admin-choice" value={choice.id} checked={adminChoice === choice.id}
                onChange={() => setAdminChoice(choice.id)} /> {choice.label}
            </label>
          ))}
        </fieldset>
      )}
      <label htmlFor="email">Work email</label>
      <input id="email" type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required />
      <label htmlFor="password">Password</label>
      <input id="password" type="password" autoComplete="current-password" value={password}
        onChange={(e) => setPassword(e.target.value)} required />
      <button className="wide" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
      <ErrorNote error={error} />
      <p className="muted small">What you can open is decided by your roles, not by this choice.</p>
    </form>
  );
}
