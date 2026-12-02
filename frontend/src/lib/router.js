// U1: one URL per page in the hash ("#/p2p-tickets/RT0002534"), owner decision Q1: no nginx change, because
// nginx sends real paths like /users/ or /admin to the services. Back/forward and shared links work.
// Kept free of React and of window, so node --test can test it.

import { screensFor } from "./roles.js";
import { ticketNumber } from "./search.js";

/** screen id (as in roles.js SCREENS, plus "home") -> the word in the URL */
export const SLUGS = {
  home: "home", chat: "chat", myrequests: "my-requests", desk: "support-desk", p2ptickets: "p2p-tickets",
  approvals: "approvals", myprojects: "my-projects", mailsim: "mail", dataadmin: "data-admin", users: "users",
  documents: "documents", retention: "retention", usage: "usage", audit: "audit", pipeline: "pipeline",
  account: "profile",
};
const BY_SLUG = Object.fromEntries(Object.entries(SLUGS).map(([id, slug]) => [slug, id]));

/** Pages that can open one ticket from the URL. */
export const TICKET_SCREENS = ["p2ptickets", "myrequests", "approvals"];

/** "#/p2p-tickets/rt2534?x=1" -> { screen: "p2ptickets", ticket: "RT0002534", query: { x: "1" } }.
 *  Unknown pages give screen null; a bad ticket part is dropped. */
export function parseHash(hash) {
  const text = String(hash ?? "").replace(/^#\/?/, "");
  const [path, search = ""] = text.split("?");
  const [slug = "", rawTicket] = path.split("/").filter(Boolean).map((p) => decodeURIComponent(p));
  const screen = slug === "" ? "home" : BY_SLUG[slug] ?? null;
  const ticket = screen && TICKET_SCREENS.includes(screen) && rawTicket ? ticketNumber(rawTicket) : null;
  return { screen, ticket, query: Object.fromEntries(new URLSearchParams(search)) };
}

/** ("p2ptickets", "RT0002534") -> "#/p2p-tickets/RT0002534"; query: { start: "purchase" } -> "?start=purchase" */
export function hashFor(screen, ticket = null, query = null) {
  let hash = `#/${SLUGS[screen] ?? "home"}`;
  if (ticket && TICKET_SCREENS.includes(screen)) hash += `/${encodeURIComponent(ticket)}`;
  const search = query ? new URLSearchParams(query).toString() : "";
  return search ? `${hash}?${search}` : hash;
}

/** May these roles open the screen? Home is for everyone; the rest is the same list as the old tabs. */
export function canOpen(screen, roles) {
  return screen === "home" || screensFor(roles).some((s) => s.id === screen);
}

/** The route the app really shows: a page the roles may not open (or an unknown one) goes to Home with a note.
 *  This only tidies the screen; P2P and the other services check every role again. */
export function resolveRoute(route, roles) {
  if (route.screen && canOpen(route.screen, roles)) return { ...route, denied: false };
  return { screen: "home", ticket: null, query: {}, denied: true };
}
