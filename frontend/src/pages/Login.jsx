import { useState } from "react";
import { login } from "../lib/api.js";
import ErrorNote from "../components/ErrorNote.jsx";

export default function Login() {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  async function submit(event) {
    event.preventDefault();
    setBusy(true);
    setError(null);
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
      <div className="brand big">Finance<span>Flow</span> AI</div>
      <p className="muted">Answers come only from finance documents your roles can read.</p>
      <label htmlFor="email">Work email</label>
      <input id="email" type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required />
      <label htmlFor="password">Password</label>
      <input id="password" type="password" autoComplete="current-password" value={password}
        onChange={(e) => setPassword(e.target.value)} required />
      <button className="wide" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
      <ErrorNote error={error} />
    </form>
  );
}
