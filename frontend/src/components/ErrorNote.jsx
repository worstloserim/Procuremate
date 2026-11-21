/** An error from the backend, with the start of its request id (find it with scripts\trace.ps1). */
export default function ErrorNote({ error }) {
  if (!error) return null;
  return (
    <div className="error-note" role="alert">
      {error.message}
      {error.requestId && <small> · request id {String(error.requestId).slice(0, 8)}</small>}
    </div>
  );
}
