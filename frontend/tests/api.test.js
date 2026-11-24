// node --test: the api helper with a fake fetch (no backend needed).
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { ApiError, call, currentUser, decodeClaims, getSession, login, logout } from "../src/lib/api.js";

function jwt(claims) {
  const part = (o) => Buffer.from(JSON.stringify(o)).toString("base64url");
  return `${part({ alg: "RS256", kid: "k" })}.${part(claims)}.signature`;
}
const TOKEN_1 = jwt({ sub: "u1", email: "ravi@company.com", roles: [{ role: "employee", scope: "global" }] });
const TOKEN_2 = jwt({ sub: "u1", email: "ravi@company.com", roles: [{ role: "employee", scope: "global" }], n: 2 });

function reply(status, body) {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json", "X-Request-ID": "req-123456" },
  });
}

let calls;
function fakeFetch(handler) {
  calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, ...options });
    return handler(url, options);
  };
}

beforeEach(async () => {
  fakeFetch(() => reply(204));
  await logout();
});

test("login keeps the tokens and shows who is signed in", async () => {
  fakeFetch(() => reply(200, { access_token: TOKEN_1, refresh_token: "r1", expires_in: 900 }));
  await login("ravi@company.com", "Sahi-Password-12345");
  assert.equal(calls[0].url, "/api/identity/auth/login");
  assert.equal(getSession().refresh_token, "r1");
  assert.deepEqual(currentUser().roles, ["employee"]);
});

test("a wrong password gives the backend's message", async () => {
  fakeFetch(() => reply(401, { code: "invalid_credentials", message: "Email or password is wrong.", request_id: "abc12345" }));
  await assert.rejects(login("ravi@company.com", "wrong"), (err) =>
    err instanceof ApiError && err.status === 401 && err.message === "Email or password is wrong." && err.requestId === "abc12345");
  assert.equal(getSession(), null);
});

test("calls go to the right service with the user's own token", async () => {
  fakeFetch(() => reply(200, { access_token: TOKEN_1, refresh_token: "r1", expires_in: 900 }));
  await login("ravi@company.com", "x");
  fakeFetch(() => reply(200, { conversations: [] }));
  const data = await call("chat", "/v1/conversations");
  assert.deepEqual(data, { conversations: [] });
  assert.equal(calls[0].url, "/api/chat/v1/conversations");
  assert.equal(calls[0].headers.Authorization, `Bearer ${TOKEN_1}`);
});

test("an expired access token is refreshed once and the call repeated", async () => {
  fakeFetch(() => reply(200, { access_token: TOKEN_1, refresh_token: "r1", expires_in: 900 }));
  await login("ravi@company.com", "x");
  let chatCalls = 0;
  fakeFetch((url) => {
    if (url.endsWith("/auth/refresh")) return reply(200, { access_token: TOKEN_2, refresh_token: "r2", expires_in: 900 });
    chatCalls += 1;
    return chatCalls === 1 ? reply(401, { code: "not_authenticated", message: "Please sign in again." }) : reply(200, { ok: true });
  });
  assert.deepEqual(await call("chat", "/v1/conversations"), { ok: true });
  assert.equal(calls.at(-1).headers.Authorization, `Bearer ${TOKEN_2}`);
  assert.equal(getSession().refresh_token, "r2");
});

test("when the refresh also fails the user is signed out", async () => {
  fakeFetch(() => reply(200, { access_token: TOKEN_1, refresh_token: "r1", expires_in: 900 }));
  await login("ravi@company.com", "x");
  fakeFetch(() => reply(401, { code: "invalid_token", message: "Please sign in again." }));
  await assert.rejects(call("chat", "/v1/conversations"), (err) => err.status === 401);
  assert.equal(getSession(), null);
});

test("JSON body and 204 replies", async () => {
  fakeFetch(() => reply(200, { access_token: TOKEN_1, refresh_token: "r1", expires_in: 900 }));
  await login("ravi@company.com", "x");
  fakeFetch(() => reply(204));
  assert.equal(await call("support", "/handoffs/claim", { method: "POST", json: { a: 1 } }), null);
  assert.equal(calls[0].url, "/api/support/handoffs/claim");
  assert.equal(calls[0].headers["Content-Type"], "application/json");
  assert.equal(calls[0].body, '{"a":1}');
});

test("P2P calls go to /api/p2p and an error keeps its details and row errors", async () => {
  fakeFetch(() => reply(200, { access_token: TOKEN_1, refresh_token: "r1", expires_in: 900 }));
  await login("ravi@company.com", "x");
  fakeFetch(() => reply(409, { code: "possible_duplicate", message: "Vendor V0003 (Acme) already exists.",
    details: { vendor_code: "V0003", name: "Acme", status: "active" } }));
  await assert.rejects(call("p2p", "/master/vendors", { method: "POST", json: { name: "acme" } }), (err) =>
    err.status === 409 && err.code === "possible_duplicate" && err.details.vendor_code === "V0003" && err.errors === null);
  assert.equal(calls[0].url, "/api/p2p/master/vendors");
  fakeFetch(() => reply(422, { code: "csv_invalid", message: "The file was not imported.",
    errors: [{ row: 3, column: "name", message: "is required" }] }));
  await assert.rejects(call("p2p", "/master/import/items", { method: "POST" }), (err) =>
    err.code === "csv_invalid" && err.errors[0].row === 3 && err.details === null);
});

test("an unreachable service gives a plain message", async () => {
  fakeFetch(() => new Response("", { status: 502 }));
  await assert.rejects(call("knowledge", "/documents"), (err) => err.status === 502 && /not reachable/.test(err.message));
});

test("decodeClaims never throws on garbage", () => {
  assert.deepEqual(decodeClaims("not-a-token"), {});
  assert.equal(decodeClaims(TOKEN_1).email, "ravi@company.com");
});
