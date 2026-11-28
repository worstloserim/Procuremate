import { useCallback, useEffect, useRef, useState } from "react";
import { call } from "../lib/api.js";
import { when } from "../lib/format.js";
import ErrorNote from "../components/ErrorNote.jsx";
import ActionButton from "../components/ActionButton.jsx";
import RolePicker from "../components/RolePicker.jsx";

const POLL_MS = 3000; // while a version is being processed

/** Knowledge admin: upload, new versions, who may read, retire and restore (design section 5). */
export default function Documents() {
  const [docs, setDocs] = useState([]);
  const [error, setError] = useState(null);
  const [panel, setPanel] = useState(null); // { id, kind: "roles" | "version" | "history" }

  const load = useCallback(async () => {
    try {
      setDocs((await call("knowledge", "/documents")).documents);
    } catch (err) {
      setError(err);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const processing = docs.some((d) => d.latest_version?.status === "processing");
  useEffect(() => {
    if (!processing) return undefined;
    const timer = setInterval(load, POLL_MS);
    return () => clearInterval(timer);
  }, [processing, load]);

  async function run(action) {
    setError(null);
    try {
      await action();
      setPanel(null);
      await load();
      return true;
    } catch (err) {
      setError(err);
      return false;
    }
  }

  const togglePanel = (id, kind) => setPanel((p) => (p?.id === id && p.kind === kind ? null : { id, kind }));

  return (
    <div className="page two-col">
      <Upload onUpload={(form) => run(() => call("knowledge", "/documents", { method: "POST", form }))} />
      <div className="card">
        <div className="card-head">
          <h2>Documents</h2>
          <button className="ghost small" onClick={load}>Refresh</button>
        </div>
        <ErrorNote error={error} />
        <table>
          <thead>
            <tr><th>Title</th><th>Status</th><th>Latest version</th><th>Who may read</th><th>Actions</th></tr>
          </thead>
          <tbody>
            {docs.length === 0 && <tr><td colSpan={5} className="muted">No documents yet. Upload one on the left.</td></tr>}
            {docs.map((d) => {
              const v = d.latest_version || {};
              const open = panel?.id === d.document_id ? panel.kind : null;
              return (
                <tr key={d.document_id}>
                  <td><b>{d.title}</b><div className="muted small">{v.file}</div></td>
                  <td><span className={`pill ${d.status}`}>{d.status}</span></td>
                  <td>
                    {v.version ? <>v{v.version} <span className={`pill ${v.status}`}>{v.status}</span></> : "–"}
                    <div className="muted small">{v.status === "ready" ? `${v.chunks ?? 0} chunks` : v.error}</div>
                  </td>
                  <td>{d.allowed_roles.map((r) => <span key={r} className="role">{r}</span>)}</td>
                  <td>
                    <div className="actions">
                      <button className="ghost small" onClick={() => togglePanel(d.document_id, "roles")}>Edit roles</button>
                      <button className="ghost small" onClick={() => togglePanel(d.document_id, "version")}>New version</button>
                      <button className="ghost small" onClick={() => togglePanel(d.document_id, "history")}>Versions</button>
                      {d.status === "active" ? (
                        <ActionButton className="ghost small" onClick={() =>
                          window.confirm("Retire this document? It disappears from answers at once.") &&
                          run(() => call("knowledge", `/documents/${d.document_id}/retire`, { method: "POST" }))}>
                          Retire
                        </ActionButton>
                      ) : (
                        <ActionButton className="ghost small" onClick={() =>
                          run(() => call("knowledge", `/documents/${d.document_id}/restore`, { method: "POST" }))}>
                          Restore
                        </ActionButton>
                      )}
                      {v.status === "failed" && (
                        <ActionButton className="small" onClick={() => run(() =>
                          call("knowledge", `/documents/${d.document_id}/versions/${v.version_id}/reprocess`, { method: "POST" }))}>
                          Reprocess
                        </ActionButton>
                      )}
                    </div>
                    {open === "roles" && (
                      <RolesPanel doc={d} onCancel={() => setPanel(null)} onSave={(roles) =>
                        run(() => call("knowledge", `/documents/${d.document_id}/access`, { method: "PUT", json: { roles } }))} />
                    )}
                    {open === "version" && (
                      <VersionPanel onCancel={() => setPanel(null)} onSave={(form) =>
                        run(() => call("knowledge", `/documents/${d.document_id}/versions`, { method: "POST", form }))} />
                    )}
                    {open === "history" && <HistoryPanel id={d.document_id} />}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Upload({ onUpload }) {
  const [title, setTitle] = useState("");
  const [roles, setRoles] = useState(["employee"]);
  const [message, setMessage] = useState(null);
  const [busy, setBusy] = useState(false);
  const fileRef = useRef(null);

  async function submit(event) {
    event.preventDefault();
    const file = fileRef.current.files[0];
    if (!file || !title.trim() || roles.length === 0) {
      setMessage("Give a title, a file and at least one role.");
      return;
    }
    const form = new FormData();
    form.append("file", file);
    form.append("title", title.trim());
    form.append("allowed_roles", roles.join(","));
    setBusy(true);
    setMessage(null);
    if (await onUpload(form)) {
      setTitle("");
      fileRef.current.value = "";
      setMessage("Uploaded. Processing has started.");
    }
    setBusy(false);
  }

  return (
    <form className="card" onSubmit={submit}>
      <h2>Upload a document</h2>
      <p className="muted small">PDF, DOCX, Markdown or TXT, up to 25 MB. It becomes searchable when processing is done.</p>
      <label htmlFor="doc-title">Title</label>
      <input id="doc-title" maxLength={255} value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Travel Policy 2026" />
      <label htmlFor="doc-file">File</label>
      <input id="doc-file" type="file" ref={fileRef} accept=".pdf,.docx,.md,.txt" />
      <label>Who may read it</label>
      <RolePicker value={roles} onChange={setRoles} />
      <button className="wide" disabled={busy}>{busy ? "Uploading…" : "Upload"}</button>
      {message && <div className="note">{message}</div>}
    </form>
  );
}

function RolesPanel({ doc, onSave, onCancel }) {
  const [roles, setRoles] = useState(doc.allowed_roles);
  return (
    <div className="panel">
      <p className="muted small">Takes effect on the next question; old cached answers fail their check.</p>
      <RolePicker value={roles} onChange={setRoles} />
      <div className="row">
        <button className="small" disabled={roles.length === 0} onClick={() => onSave(roles)}>Save roles</button>
        <button className="ghost small" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

function VersionPanel({ onSave, onCancel }) {
  const fileRef = useRef(null);
  const [busy, setBusy] = useState(false);
  async function save() {
    const file = fileRef.current.files[0];
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    setBusy(true);
    await onSave(form);
    setBusy(false);
  }
  return (
    <div className="panel">
      <p className="muted small">The current version keeps answering until the new one is ready.</p>
      <input type="file" ref={fileRef} accept=".pdf,.docx,.md,.txt" />
      <div className="row">
        <ActionButton className="small" disabled={busy} onClick={save}>Upload new version</ActionButton>
        <button className="ghost small" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

function HistoryPanel({ id }) {
  const [versions, setVersions] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => {
    call("knowledge", `/documents/${id}`).then((d) => setVersions(d.versions)).catch(setError);
  }, [id]);
  if (error) return <div className="panel"><ErrorNote error={error} /></div>;
  if (!versions) return <div className="panel muted small">Loading versions…</div>;
  return (
    <div className="panel">
      {versions.map((v) => (
        <div key={v.version_id} className="small">
          v{v.version} <span className={`pill ${v.status}`}>{v.status}</span> {v.current && <b>current</b>}{" "}
          <span className="muted">
            {v.file} · {when(v.uploaded_at)}{v.chunks ? ` · ${v.chunks} chunks` : ""}{v.error ? ` · ${v.error}` : ""}
          </span>
        </div>
      ))}
    </div>
  );
}
