// node --test: U1 portal helpers (router, sidebar, search, theme, storage, busy guard, Home).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { canOpen, hashFor, parseHash, resolveRoute } from "../src/lib/router.js";
import { ICONS, PRODUCT, breadcrumbs, initials, navFor, nextIndex, pageTitle } from "../src/lib/nav.js";
import { findTicket, notFoundText, searchPlan, searchProblem, ticketNumber } from "../src/lib/search.js";
import { THEME, TEXT_PAIRS, contrast } from "../src/lib/theme.js";
import { readFlag, writeFlag } from "../src/lib/storage.js";
import { singleFlight } from "../src/lib/busy.js";
import { attentionText, homeCards, openRequests, sourcingWaiting, waitingForMe } from "../src/lib/home.js";
import { ALL_ROLES } from "../src/lib/roles.js";

// ---------------------------------------------------------------- router
test("hash URLs: each page and ticket has its own link", () => {
  assert.deepEqual(parseHash("#/p2p-tickets/RT0002534"), { screen: "p2ptickets", ticket: "RT0002534", query: {} });
  assert.equal(parseHash("#/p2p-tickets/rt2534").ticket, "RT0002534");        // normalised from the URL too
  assert.equal(parseHash("#/my-requests/2534").ticket, "RT0002534");
  assert.equal(parseHash("#/approvals/RT0002534").screen, "approvals");
  assert.equal(parseHash("#/p2p-tickets/not-a-ticket").ticket, null);
  assert.equal(parseHash("#/data-admin/RT0002534").ticket, null);              // only ticket pages take one
  assert.equal(parseHash("").screen, "home");
  assert.equal(parseHash("#/").screen, "home");
  assert.equal(parseHash("#/nothing-here").screen, null);
  assert.deepEqual(parseHash("#/chat?start=purchase").query, { start: "purchase" });
  assert.equal(hashFor("p2ptickets", "RT0002534"), "#/p2p-tickets/RT0002534");
  assert.equal(hashFor("chat", null, { start: "purchase" }), "#/chat?start=purchase");
  assert.equal(hashFor("account"), "#/profile");
  for (const screen of ["home", "chat", "myrequests", "desk", "p2ptickets", "approvals", "myprojects", "mailsim",
    "dataadmin", "users", "documents", "retention", "account"]) {
    assert.equal(parseHash(hashFor(screen)).screen, screen, screen);             // round trip
  }
});

test("a page the roles may not open goes to Home (the service still checks the role)", () => {
  assert.equal(canOpen("home", []), true);
  assert.equal(canOpen("p2ptickets", ["employee"]), false);
  assert.equal(canOpen("p2ptickets", ["procurement"]), true);
  assert.deepEqual(resolveRoute(parseHash("#/users"), ["employee"]), { screen: "home", ticket: null, query: {}, denied: true });
  assert.equal(resolveRoute(parseHash("#/users"), ["finance_admin"]).denied, false);
  assert.equal(resolveRoute(parseHash("#/nowhere"), ["employee"]).screen, "home");
});

// ---------------------------------------------------------------- sidebar
const navIds = (roles) => navFor(roles).map((s) => [s.id, s.items.map((i) => i.id)]);

test("sidebar sections and items follow the old tab rules; My profile is in the account menu", () => {
  assert.deepEqual(navIds(["employee"]), [["main", ["home", "chat", "myrequests"]]]);
  assert.deepEqual(navIds(["employee", "finance_support_agent"]),
    [["main", ["home", "chat", "myrequests"]], ["work", ["p2ptickets", "desk", "mailsim"]], ["admin", ["pipeline"]]]);
  assert.deepEqual(navIds(["employee", "partner"]),
    [["main", ["home", "chat", "myrequests"]], ["work", ["approvals", "myprojects"]]]);
  assert.deepEqual(navIds(["procurement"]),
    [["main", ["home", "chat", "myrequests"]], ["work", ["p2ptickets", "mailsim"]], ["admin", ["dataadmin"]]]);
  assert.deepEqual(navIds(["finance_admin"]),
    [["main", ["home", "chat", "myrequests"]], ["work", ["mailsim"]], ["admin", ["users", "retention", "usage", "pipeline"]]]);
  assert.deepEqual(navIds(["knowledge_admin"]), [["main", ["home", "chat", "myrequests"]], ["admin", ["documents"]]]);
  for (const role of ALL_ROLES) {
    const items = navFor([role]).flatMap((s) => s.items);
    assert.ok(!items.some((i) => i.id === "account"), role);                  // never in the sidebar
    for (const i of items) assert.ok(ICONS[i.id] && i.label, i.id);            // every item has an icon and a name
  }
});

test("page names: ProcureMate chat, User admin; breadcrumbs on inner pages", () => {
  assert.equal(PRODUCT, "ProcureMate");
  assert.equal(pageTitle("chat"), "ProcureMate");
  assert.equal(pageTitle("users"), "User admin");
  assert.equal(pageTitle("home"), "Home");
  assert.deepEqual(breadcrumbs({ screen: "home" }), []);
  assert.deepEqual(breadcrumbs({ screen: "p2ptickets", ticket: "RT0002534" }).map((c) => c.label),
    ["P2P tickets", "RT0002534"]);
  assert.deepEqual(breadcrumbs({ screen: "approvals", ticket: null }).map((c) => c.label), ["Approvals"]);
});

test("account initials and arrow keys in the menu", () => {
  assert.equal(initials("Ravi Kumar Sharma", "r@x.com"), "RS");
  assert.equal(initials("anita", "a@x.com"), "A");
  assert.equal(initials(null, "priya@company.com"), "P");
  assert.equal(initials("", ""), "?");
  assert.equal(nextIndex(0, "ArrowDown", 2), 1);
  assert.equal(nextIndex(1, "ArrowDown", 2), 0);
  assert.equal(nextIndex(0, "ArrowUp", 2), 1);
  assert.equal(nextIndex(-1, "ArrowDown", 2), 0);
  assert.equal(nextIndex(1, "Home", 2), 0);
  assert.equal(nextIndex(0, "End", 2), 1);
  assert.equal(nextIndex(0, "a", 2), 0);
});

// ---------------------------------------------------------------- search
test("ticket numbers: RT0002534, rt2534 and 2534 all find RT0002534 (same rule as P2P)", () => {
  for (const typed of ["RT0002534", "rt2534", "2534", " Rt 0002534 ", "0002534"]) {
    assert.equal(ticketNumber(typed), "RT0002534", typed);
  }
  assert.equal(ticketNumber("pt12"), "PT0000012");
  for (const bad of ["", "RT", "abc", "RT-2534", "12345678", "XX2534", null]) assert.equal(ticketNumber(bad), null, bad);
  assert.equal(searchProblem("2534"), null);
  assert.match(searchProblem("laptop"), /ticket number/);
  assert.equal(notFoundText("RT0002534"), "No ticket RT0002534 that you can open.");
});

test("global search plan per role", () => {
  assert.deepEqual(searchPlan(["employee"]), ["mine"]);
  assert.deepEqual(searchPlan(["employee", "partner"]), ["approvals", "mine"]);
  assert.deepEqual(searchPlan(["finance_support_agent"]), ["staff", "mine"]);
  assert.deepEqual(searchPlan(["procurement"]), ["staff", "mine"]);
});

/** A fake api.js call: path -> answer object, or an error status. */
function fakeCall(answers) {
  const calls = [];
  const fn = async (service, path) => {
    calls.push(path);
    const answer = answers[path];
    if (typeof answer === "number") throw Object.assign(new Error("x"), { status: answer });
    if (answer === undefined) throw Object.assign(new Error("down"), { status: 503 });
    return answer;
  };
  fn.calls = calls;
  return fn;
}

test("staff search uses GET /tickets/{n}; 404 and 403 both mean 'not found'", async () => {
  const ok = fakeCall({ "/tickets/RT0002534": { ticket_number: "RT0002534" } });
  assert.deepEqual(await findTicket("RT0002534", ["finance_support_agent"], ok), { screen: "p2ptickets", ticket: "RT0002534" });
  for (const status of [403, 404]) {
    const hidden = fakeCall({ "/tickets/RT0002534": status, "/my/tickets?number=RT0002534": { tickets: [] } });
    assert.equal(await findTicket("RT0002534", ["procurement"], hidden), null, String(status));
  }
  // procurement's own catalogue request is not a staff ticket for it, but it is in My requests
  const own = fakeCall({ "/tickets/RT0002534": 404,
    "/my/tickets?number=RT0002534": { tickets: [{ ticket_number: "RT0002534" }] } });
  assert.deepEqual(await findTicket("RT0002534", ["procurement"], own), { screen: "myrequests", ticket: "RT0002534" });
});

test("partner search: approvals pending, then decided, then own requests; requester: own requests", async () => {
  const decided = fakeCall({ "/approvals?state=pending&number=RT0002534": { approvals: [] },
    "/approvals?state=decided&number=RT0002534": { approvals: [{ ticket_number: "RT0002534" }] } });
  assert.deepEqual(await findTicket("RT0002534", ["partner"], decided), { screen: "approvals", ticket: "RT0002534" });
  const requester = fakeCall({ "/my/tickets?number=RT0002534": { tickets: [] } });
  assert.equal(await findTicket("RT0002534", ["employee"], requester), null);
  assert.deepEqual(requester.calls, ["/my/tickets?number=RT0002534"]);          // never the staff endpoint
  await assert.rejects(findTicket("RT0002534", ["employee"], fakeCall({})));     // service down is not "not found"
});

// ---------------------------------------------------------------- theme
test("every text colour pair passes WCAG AA (4.5:1)", () => {
  for (const [text, background, where] of TEXT_PAIRS) {
    const ratio = contrast(THEME[text], THEME[background]);
    assert.ok(ratio >= 4.5, `${text} on ${background} (${where}): ${ratio.toFixed(2)}`);
  }
  assert.ok(contrast("#FFFFFF", THEME.primary) < 4.5);                        // why buttons use dark text
  assert.equal(contrast("#000000", "#FFFFFF").toFixed(1), "21.0");
});

test("styles.css uses exactly the theme colours", () => {
  const css = readFileSync(new URL("../src/styles.css", import.meta.url), "utf8");
  const root = css.slice(css.indexOf(":root {"), css.indexOf("}", css.indexOf(":root {")));
  for (const [name, value] of Object.entries(THEME)) {
    assert.match(root, new RegExp(`--${name}: ${value};`, "i"), name);
  }
  assert.equal(THEME.primary, "#F59E0B");
  assert.equal(THEME.ink, "#1F2937");
  assert.equal(THEME.link, "#B45309");
  assert.equal(THEME.panel, "#F9FAFB");
});

// ---------------------------------------------------------------- storage and busy guard
test("the sidebar setting is kept safely; a broken storage just gives the default", () => {
  const box = new Map();
  const good = { getItem: (k) => box.get(k) ?? null, setItem: (k, v) => box.set(k, v) };
  assert.equal(readFlag("k", false, good), false);
  assert.equal(writeFlag("k", true, good), true);
  assert.equal(readFlag("k", false, good), true);
  const broken = { getItem: () => { throw new Error("blocked"); }, setItem: () => { throw new Error("full"); } };
  assert.equal(readFlag("k", true, broken), true);
  assert.equal(writeFlag("k", true, broken), false);
  assert.equal(readFlag("k", false), false);                                    // node: no localStorage at all
});

test("a second click while the request runs is ignored; the same arguments are passed", async () => {
  const seen = [];
  const states = [];
  let release;
  const run = singleFlight(async (x) => { seen.push(x); await new Promise((r) => { release = r; }); return x; },
    (busy) => states.push(busy));
  const first = run("a");
  const second = await run("b");                                               // ignored
  release();
  assert.equal(await first, "a");
  assert.equal(second, undefined);
  assert.deepEqual(seen, ["a"]);
  assert.deepEqual(states, [true, false]);
  const third = run("c");                                                      // after it ended, a new click runs
  release();
  assert.equal(await third, "c");
  assert.deepEqual(seen, ["a", "c"]);
});

// ---------------------------------------------------------------- Home
test("Home cards per role", () => {
  assert.deepEqual(homeCards(["employee"]), ["requests"]);
  assert.deepEqual(homeCards(["finance_support_agent"]), ["requests", "agent"]);
  assert.deepEqual(homeCards(["employee", "partner"]), ["requests", "approvals"]);
  assert.deepEqual(homeCards(["procurement"]), ["requests", "sourcing"]);
});

test("Home lists: open requests with the latest update, what waits for the agent, open sourcing", () => {
  const mine = openRequests([
    { ticket_number: "RT1", status: "in_progress", customer_notes: [{ body: "a" }, { body: "b" }] },
    { ticket_number: "RT2", status: "closed", customer_notes: [] },
    { ticket_number: "RT3", status: "new" },
  ]);
  assert.deepEqual(mine.map((t) => [t.ticket_number, t.latest?.body ?? null]), [["RT1", "b"], ["RT3", null]]);
  const waiting = waitingForMe([{ ticket_number: "RT1", status: "in_progress", attention: ["recommended"] },
    { ticket_number: "RT2", status: "in_progress", attention: [] }, { ticket_number: "RT3", status: "in_progress" }]);
  assert.deepEqual(waiting.map((t) => t.ticket_number), ["RT1"]);
  assert.equal(attentionText(["recommended", "po_on_hold"]), "Quote recommended: finalise it · PO on hold");
  assert.equal(attentionText(["quote_needs_review", "po_date_needs_review"]),
    "Vendor quote needs review · Vendor's PO reply needs review");
  const sourcing = sourcingWaiting([
    { ticket_number: "RT1", status: "awaiting_procurement", source: "non_catalogue", sourcing: { status: "open" } },
    { ticket_number: "RT2", status: "awaiting_procurement", source: "non_catalogue", sourcing: { status: "quote_requested" } },
    { ticket_number: "PT1", status: "new", source: "catalogue", sourcing: null },
  ]);
  assert.deepEqual(sourcing.map((t) => t.ticket_number), ["RT1"]);
});
