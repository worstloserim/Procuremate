// U1: the ticket search. Same rule as P2P's views.normalise_number(), so the page and the server agree.
// "RT0002534", "rt2534", "2534" -> "RT0002534"; "pt12" -> "PT0000012"; anything else -> null.
// P3.2: FT and EX numbers too, and a pasted link ("http://…/#/p2p-tickets/RT0002534") counts as its last part.

const NUMBER_RE = /^\s*(RT|PT|FT|EX)?\s*0*(\d{1,7})\s*$/i;

export function ticketNumber(text) {
  let value = (text ?? "").trim().split("?")[0].replace(/\/+$/, "");
  if (value.includes("/")) value = value.slice(value.lastIndexOf("/") + 1);
  const match = NUMBER_RE.exec(value);
  if (!match) return null;
  return `${(match[1] || "RT").toUpperCase()}${match[2].padStart(7, "0")}`;
}

/** One message for "does not exist" AND "not yours", so a search never tells that a ticket exists. */
export function notFoundText(number) {
  return `No ticket ${number} that you can open.`;
}

export const BAD_NUMBER_TEXT = "Type a ticket number, for example RT0002534 or 2534.";

/** The problem with a typed search, or null when it is a ticket number. */
export function searchProblem(text) {
  if (!(text ?? "").trim()) return "Type a ticket number.";
  return ticketNumber(text) ? null : BAD_NUMBER_TEXT;
}

const STAFF = ["finance_support_agent", "procurement"];

/** U1 (owner 28 Nov): where the global search looks, in order, for the user's roles.
 *  staff -> GET /tickets/{n}; partner -> /approvals?number= (pending, then decided); everyone -> /my/tickets?number=.
 *  The first place that finds it wins; P2P checks the roles itself every time. */
export function searchPlan(roles) {
  const plan = [];
  if (roles.some((r) => STAFF.includes(r))) plan.push("staff");
  if (roles.includes("partner")) plan.push("approvals");
  plan.push("mine");
  return plan;
}

/** The page that shows a found ticket, for each place in the plan. */
export const SEARCH_SCREEN = { staff: "p2ptickets", approvals: "approvals", mine: "myrequests" };

const HIDDEN = [403, 404];   // "not allowed" and "not found" look the same to the user

/** Find a (normalised) ticket number along the plan. call(service, path) is api.js call (a fake in tests).
 *  -> { screen, ticket } or null (not found OR not allowed). Other errors (service down) are thrown. */
export async function findTicket(number, roles, call) {
  const enc = encodeURIComponent(number);
  for (const step of searchPlan(roles)) {
    try {
      if (step === "staff") {
        await call("p2p", `/tickets/${enc}`);
        return { screen: SEARCH_SCREEN.staff, ticket: number };
      }
      if (step === "approvals") {
        for (const state of ["pending", "decided"]) {
          const found = (await call("p2p", `/approvals?state=${state}&number=${enc}`)).approvals;
          if (found.length) return { screen: SEARCH_SCREEN.approvals, ticket: found[0].ticket_number };
        }
      }
      if (step === "mine") {
        const found = (await call("p2p", `/my/tickets?number=${enc}`)).tickets;
        if (found.length) return { screen: SEARCH_SCREEN.mine, ticket: found[0].ticket_number };
      }
    } catch (err) {
      if (!HIDDEN.includes(err?.status)) throw err;
    }
  }
  return null;
}

export const SEARCH_DOWN_TEXT = "The search is not available right now. Please try again.";
