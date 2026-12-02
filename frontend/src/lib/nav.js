// U1: the sidebar sections, page titles, breadcrumbs and the account initials.
// Which pages a user may open still comes ONLY from roles.js screensFor() (the same rules as the old tabs);
// this file only groups them. Every service checks the token and the role itself.

import { SCREENS, screensFor } from "./roles.js";

export const PRODUCT = "ProcureMate";
export const TAGLINE = "Your finance and purchase assistant";

/** Sections in the order shown. "My profile" (account) is in the account menu only. */
export const SECTIONS = [
  { id: "main", label: "Main", items: ["home", "chat", "myrequests"] },
  { id: "work", label: "Work", items: ["p2ptickets", "desk", "approvals", "myprojects", "mailsim"] },
  { id: "admin", label: "Admin", items: ["dataadmin", "users", "documents", "retention", "usage", "audit", "pipeline"] },
];

/** Icon name per page (components/Icon.jsx draws them). */
export const ICONS = {
  home: "home", chat: "chat", myrequests: "list", p2ptickets: "ticket", desk: "headset", approvals: "check",
  myprojects: "folder", mailsim: "mail", dataadmin: "database", users: "users", documents: "file",
  retention: "clock", usage: "chart", audit: "shield", pipeline: "flow", account: "user",
};

const TITLES = { home: "Home", ...Object.fromEntries(SCREENS.map((s) => [s.id, s.label])) };

export function pageTitle(screen) {
  return TITLES[screen] ?? "Home";
}

/** The sidebar for these roles: only allowed items, and a section with no item is left out. */
export function navFor(roles) {
  const allowed = new Set(["home", ...screensFor(roles).map((s) => s.id)]);
  return SECTIONS
    .map((section) => ({
      ...section,
      items: section.items.filter((id) => allowed.has(id)).map((id) => ({ id, label: pageTitle(id), icon: ICONS[id] })),
    }))
    .filter((section) => section.items.length > 0);
}

/** "P2P tickets › RT0002534". Nothing on Home. The last crumb is the current page (no link). */
export function breadcrumbs(route) {
  if (!route?.screen || route.screen === "home") return [];
  const page = { label: pageTitle(route.screen), screen: route.screen, ticket: null };
  return route.ticket ? [page, { label: route.ticket, screen: route.screen, ticket: route.ticket }] : [page];
}

/** "Ravi Kumar" -> "RK"; "anita@company.com" -> "A"; nothing -> "?". */
export function initials(name, email) {
  const words = String(name ?? "").trim().split(/\s+/).filter(Boolean);
  if (words.length >= 2) return (words[0][0] + words.at(-1)[0]).toUpperCase();
  if (words.length === 1) return words[0][0].toUpperCase();
  const mail = String(email ?? "").trim();
  return mail ? mail[0].toUpperCase() : "?";
}

/** The next item index for arrow keys in a menu (wraps around). */
export function nextIndex(current, key, count) {
  if (count <= 0) return -1;
  if (key === "ArrowDown") return (current + 1) % count;
  if (key === "ArrowUp") return (current - 1 + count) % count;
  if (key === "Home") return 0;
  if (key === "End") return count - 1;
  return current;
}
