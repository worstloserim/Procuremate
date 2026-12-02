// Which screens a user sees. This only tidies the menu:
// every service still checks the token and role itself, so hiding a screen is not the security.

export const ROLE_NAMES = {
  employee: "Finance Employee",
  finance_support_agent: "Finance Support Agent",
  finance_admin: "Finance Administrator",
  knowledge_admin: "Knowledge Administrator",
  auditor: "Auditor",
  data_admin: "Data Administrator",
  procurement: "Procurement",
  partner: "Reporting Partner",
};

export const ALL_ROLES = Object.keys(ROLE_NAMES);

// roles: null = every signed-in user
export const SCREENS = [
  { id: "chat", label: "ProcureMate", roles: null },   // U1: was "Ask finance"; opens from the sidebar
  { id: "myrequests", label: "My requests", roles: null },
  { id: "desk", label: "Support desk", roles: ["finance_support_agent"] },
  { id: "p2ptickets", label: "P2P tickets", roles: ["finance_support_agent", "procurement"] },
  { id: "documents", label: "Documents", roles: ["knowledge_admin"] },
  { id: "users", label: "User admin", roles: ["finance_admin"] },
  { id: "retention", label: "Retention", roles: ["finance_admin", "auditor"] },
  { id: "usage", label: "Usage & cost", roles: ["finance_admin", "data_admin"] },   // C0
  { id: "audit", label: "Audit trail", roles: ["auditor"] },                         // C2: read only
  // P5 (demo only): live pipeline steps; Chat answers 404 while PIPELINE_VIEW_ENABLED is off (owner decision 3)
  { id: "pipeline", label: "Pipeline monitor", roles: ["finance_admin", "data_admin", "finance_support_agent"] },
  { id: "dataadmin", label: "Data admin", roles: ["data_admin", "procurement"] },
  { id: "myprojects", label: "My projects", roles: ["partner"] },
  { id: "approvals", label: "Approvals", roles: ["partner"] },
  // P2.2: procurement opens it too, to add simulated vendor replies (it sees only the form, not the inbox)
  { id: "mailsim", label: "Mail simulator", roles: ["finance_support_agent", "data_admin", "finance_admin", "auditor", "procurement"] },
  { id: "account", label: "My profile", roles: null },
];

export function screensFor(roles) {
  return SCREENS.filter((screen) => !screen.roles || screen.roles.some((r) => roles.includes(r)));
}

// "Login as Admin" choices (P2P_DESIGN section 8). The button only picks the first screen;
// what the person can open still comes from the roles in the token.
// pending: true = that role's own pages come in a later batch (none today; kept for later roles).
// Procurement lands on Data admin too, where it sees only the Vendors and Vendor-items tabs.
export const ADMIN_CHOICES = [
  { id: "finance_agent", label: "Finance agent", role: "finance_support_agent", screen: "desk" },
  { id: "data_admin", label: "Data admin", role: "data_admin", screen: "dataadmin" },
  { id: "auditor", label: "Auditor", role: "auditor", screen: "retention" },
  { id: "procurement", label: "Procurement", role: "procurement", screen: "dataadmin" },
];

/** First screen after sign-in, plus a note to show (or null). choice: "user" or an ADMIN_CHOICES id.
 *  U1 (owner decision Q5, 28 Nov): Home is the first page for everyone, the Admin choices included; their own
 *  pages are one click away in the sidebar. A choice without the role still gets the note. */
export function startScreen(choice, roles) {
  const admin = ADMIN_CHOICES.find((c) => c.id === choice);
  if (!admin) return { screen: "home", notice: null };
  if (!roles.includes(admin.role)) {
    return {
      screen: "home",
      notice: `You don't have the ${admin.label} role, so you see your normal pages.`,
    };
  }
  const notice = admin.pending ? `${admin.label} pages come in a later batch.` : null;
  return { screen: "home", notice };
}
