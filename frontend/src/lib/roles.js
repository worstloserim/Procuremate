// Which screens a user sees. This only tidies the menu:
// every service still checks the token and role itself, so hiding a screen is not the security.

export const ROLE_NAMES = {
  employee: "Finance Employee",
  finance_support_agent: "Finance Support Agent",
  finance_admin: "Finance Administrator",
  knowledge_admin: "Knowledge Administrator",
  auditor: "Auditor",
};

export const ALL_ROLES = Object.keys(ROLE_NAMES);

// roles: null = every signed-in user
export const SCREENS = [
  { id: "chat", label: "Ask finance", roles: null },
  { id: "desk", label: "Support desk", roles: ["finance_support_agent"] },
  { id: "documents", label: "Documents", roles: ["knowledge_admin"] },
  { id: "users", label: "Users", roles: ["finance_admin"] },
  { id: "retention", label: "Retention", roles: ["finance_admin", "auditor"] },
  { id: "account", label: "My account", roles: null },
];

export function screensFor(roles) {
  return SCREENS.filter((screen) => !screen.roles || screen.roles.some((r) => roles.includes(r)));
}
