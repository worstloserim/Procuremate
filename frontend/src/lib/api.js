// The one place that talks to the backend.
// Every path starts with /api/<service>; the Vite proxy (vite.config.js) sends it to the right port.
// The tokens come from Identity. Every other service checks them itself (DESIGN.md section 2).

export const SERVICES = {
  identity: "/api/identity",
  knowledge: "/api/knowledge",
  chat: "/api/chat",
  support: "/api/support",
  p2p: "/api/p2p",
};

const STORE_KEY = "ff_session";

export class ApiError extends Error {
  constructor(status, message, code = null, requestId = null, body = {}) {
    super(message);
    this.status = status;
    this.code = code;
    this.requestId = requestId;
    // Extra parts of the error body some pages use (P2P: details, and the CSV row list in errors).
    this.details = body?.details ?? null;
    this.errors = body?.errors ?? null;
  }
}

// ---------- session (access + refresh token) ----------
// Kept in sessionStorage: it survives a page reload but ends when the tab is closed.

function storage() {
  try {
    return globalThis.sessionStorage ?? null;
  } catch {
    return null; // blocked storage: the session simply lives in memory
  }
}

function readStored() {
  try {
    const raw = storage()?.getItem(STORE_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

let session = readStored();
const listeners = new Set();

function setSession(value) {
  session = value;
  try {
    if (value) storage()?.setItem(STORE_KEY, JSON.stringify(value));
    else storage()?.removeItem(STORE_KEY);
  } catch {
    /* storage is only a convenience */
  }
  listeners.forEach((listener) => listener(value));
}

export function getSession() {
  return session;
}

/** Call fn whenever the user signs in, gets new tokens or is signed out. Returns an "unsubscribe". */
export function onSessionChange(fn) {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

/** The claims inside a JWT. Only for showing who is signed in: the backend does the real check. */
export function decodeClaims(token) {
  try {
    const part = token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = part + "=".repeat((4 - (part.length % 4)) % 4);
    const bytes = Uint8Array.from(atob(padded), (c) => c.charCodeAt(0));
    return JSON.parse(new TextDecoder().decode(bytes));
  } catch {
    return {};
  }
}

export function currentUser() {
  if (!session) return null;
  const claims = decodeClaims(session.access_token);
  return {
    id: claims.sub,
    email: claims.email,
    department: claims.department,
    roles: (claims.roles || []).map((r) => r.role),
  };
}

// ---------- errors ----------

async function readError(response) {
  let body = {};
  try {
    body = await response.json();
  } catch {
    /* no JSON body (for example the proxy could not reach the service) */
  }
  let message = body.message;
  if (!message && Array.isArray(body.detail)) {
    message = "Please check the form: " + body.detail.map((d) => d.msg).join("; ");
  }
  if (!message && typeof body.detail === "string") message = body.detail;
  if (!message && response.status >= 500) message = "The service is not reachable right now. Please try again.";
  if (!message) message = `Request failed (${response.status}).`;
  return new ApiError(response.status, message, body.code ?? null,
    body.request_id ?? response.headers.get("x-request-id"), body);
}

// ---------- sign in, refresh, sign out ----------

function jsonPost(url, body) {
  return fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function login(email, password) {
  const response = await jsonPost(`${SERVICES.identity}/auth/login`, { email, password });
  if (!response.ok) throw await readError(response);
  setSession(await response.json());
}

let refreshing = null;

/** New token pair from the refresh token. Many calls at once share one refresh. */
function refreshTokens() {
  if (!session?.refresh_token) return Promise.resolve(false);
  if (!refreshing) {
    const token = session.refresh_token;
    refreshing = (async () => {
      try {
        const response = await jsonPost(`${SERVICES.identity}/auth/refresh`, { refresh_token: token });
        if (!response.ok) return false;
        setSession(await response.json());
        return true;
      } catch {
        return false;
      } finally {
        refreshing = null;
      }
    })();
  }
  return refreshing;
}

export async function logout() {
  const token = session?.refresh_token;
  setSession(null);
  if (token) {
    try {
      await jsonPost(`${SERVICES.identity}/auth/logout`, { refresh_token: token });
    } catch {
      /* signed out locally anyway */
    }
  }
}

// ---------- calls ----------

/**
 * Call a backend service with the signed-in user's own token.
 *   call("chat", "/v1/conversations")
 *   call("chat", "/v1/chat", { method: "POST", json: { message } })
 *   call("knowledge", "/documents", { method: "POST", form: formData })
 *   call("chat", "/v1/chat/stream", { method: "POST", json, raw: true })  -> the Response itself
 * An expired access token (401) is refreshed once and the call is repeated.
 * signal: an AbortSignal to stop the call (P5: the pipeline monitor's stream when the page closes).
 * Returns the JSON body, or null for 204. Throws ApiError otherwise.
 */
export async function call(service, path, { method = "GET", json, form, raw = false, signal } = {}) {
  const send = () => {
    const headers = {};
    if (session) headers.Authorization = `Bearer ${session.access_token}`;
    let body;
    if (form) {
      body = form; // the browser sets the multipart Content-Type itself
    } else if (json !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(json);
    }
    return fetch(SERVICES[service] + path, { method, headers, body, signal });
  };

  let response = await send();
  if (response.status === 401 && session) {
    if (await refreshTokens()) {
      response = await send();
    } else {
      setSession(null);
      throw new ApiError(401, "Your session has ended. Please sign in again.", "not_authenticated");
    }
  }
  if (!response.ok) throw await readError(response);
  if (raw) return response;
  if (response.status === 204) return null;
  return response.json();
}

/** "up", "degraded" (the service answers but a dependency is down) or "down". No token needed. */
export async function serviceHealth(service) {
  try {
    const response = await fetch(`${SERVICES[service]}/health/ready`);
    if (response.ok) return "up";
    return response.status === 503 ? "degraded" : "down";
  } catch {
    return "down";
  }
}
