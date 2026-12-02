import { useCallback, useEffect, useRef, useState } from "react";
import { call, currentUser, getSession, logout, onSessionChange } from "./lib/api.js";
import { startScreen } from "./lib/roles.js";
import { PRODUCT, pageTitle } from "./lib/nav.js";
import { hashFor, parseHash, resolveRoute } from "./lib/router.js";
import { SEARCH_DOWN_TEXT, findTicket, notFoundText } from "./lib/search.js";
import { SIDEBAR_KEY, readFlag, writeFlag } from "./lib/storage.js";
import Breadcrumbs from "./components/Breadcrumbs.jsx";
import Sidebar from "./components/Sidebar.jsx";
import TopBar from "./components/TopBar.jsx";
import UpdateBar from "./components/UpdateBar.jsx";
import Login from "./pages/Login.jsx";
import Home from "./pages/Home.jsx";
import Chat from "./pages/Chat.jsx";
import SupportDesk from "./pages/SupportDesk.jsx";
import Documents from "./pages/Documents.jsx";
import Users from "./pages/Users.jsx";
import Retention from "./pages/Retention.jsx";
import Usage from "./pages/Usage.jsx";
import Audit from "./pages/Audit.jsx";
import Account from "./pages/Account.jsx";
import DataAdmin from "./pages/DataAdmin.jsx";
import MyProjects from "./pages/MyProjects.jsx";
import MyRequests from "./pages/MyRequests.jsx";
import P2PTickets from "./pages/P2PTickets.jsx";
import Approvals from "./pages/Approvals.jsx";
import MailSimulator from "./pages/MailSimulator.jsx";
import PipelineMonitor from "./pages/PipelineMonitor.jsx";

const PAGES = {
  home: Home, chat: Chat, myrequests: MyRequests, desk: SupportDesk, p2ptickets: P2PTickets, documents: Documents,
  users: Users, retention: Retention, usage: Usage, audit: Audit, dataadmin: DataAdmin, myprojects: MyProjects, account: Account,
  approvals: Approvals, mailsim: MailSimulator, pipeline: PipelineMonitor,
};

/** "#/p2p-tickets/RT0002534" -> go there (one history entry, so Back works). */
export function go(screen, ticket = null, query = null) {
  const hash = hashFor(screen, ticket, query);
  if (window.location.hash !== hash) window.location.hash = hash;
}

export default function App() {
  const [session, setSession] = useState(getSession());
  const [hash, setHash] = useState(window.location.hash);
  const [notice, setNotice] = useState(null);
  const [name, setName] = useState(null);
  const [collapsed, setCollapsed] = useState(() => readFlag(SIDEBAR_KEY, false));
  const [menuOpen, setMenuOpen] = useState(false);
  const loginChoice = useRef(null); // "user" or an Admin choice, set by the login page

  useEffect(() => {
    const onHash = () => setHash(window.location.hash);
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(
    () =>
      onSessionChange((value) => {
        setSession(value);
        if (value && loginChoice.current) {
          // First sign-in only (a token refresh does not move the user). Home, unless a shared link was opened.
          const start = startScreen(loginChoice.current, currentUser().roles);
          loginChoice.current = null;
          const target = parseHash(window.location.hash);
          if (!target.screen || target.screen === "home" || target.screen === "account") go(start.screen);
          setNotice(start.notice);
        }
        if (!value) {
          setNotice(null);
          setName(null);
        }
      }),
    [],
  );

  const user = session ? currentUser() : null;
  const userId = user?.id;

  useEffect(() => {
    if (!userId) return;
    call("identity", "/users/me").then((me) => setName(me.full_name || null)).catch(() => setName(null));
  }, [userId]);

  const route = user ? resolveRoute(parseHash(hash), user.roles) : null;
  const title = route ? pageTitle(route.screen) : "Sign in";

  useEffect(() => {
    document.title = `${title} · ${PRODUCT}`;
  }, [title]);

  useEffect(() => {
    if (route?.denied && hash && parseHash(hash).screen !== "home") {
      setNotice("That page is not open for your roles, so you see Home.");
      window.history.replaceState(null, "", hashFor("home"));
      setHash(hashFor("home"));
    }
  }, [route?.denied, hash]);

  const toggleCollapse = useCallback(() => {
    setCollapsed((value) => {
      writeFlag(SIDEBAR_KEY, !value);
      return !value;
    });
  }, []);

  const closeMenu = useCallback((focusMenuButton) => {
    setMenuOpen(false);
    if (focusMenuButton) document.querySelector(".menu-btn")?.focus();
  }, []);

  const search = useCallback(async (number) => {
    try {
      const found = await findTicket(number, user.roles, call);
      if (!found) return notFoundText(number);
      go(found.screen, found.ticket);
      return null;
    } catch {
      return SEARCH_DOWN_TEXT;
    }
  }, [user?.roles]);

  function signOut() {
    window.history.replaceState(null, "", hashFor("home"));   // the next person starts on Home
    setHash(hashFor("home"));
    logout();
  }

  if (!user) return <Login onChoice={(choice) => (loginChoice.current = choice)} />;

  const Page = PAGES[route.screen];
  return (
    <div className={`shell ${collapsed ? "is-collapsed" : ""}`}>
      <a className="skip-link" href="#main">Skip to content</a>
      <TopBar title={title} user={user} name={name} onSearch={search} onSignOut={signOut}
        menuOpen={menuOpen} onMenu={() => setMenuOpen(!menuOpen)} />
      <div className="frame">
        <Sidebar roles={user.roles} active={route.screen} collapsed={collapsed} onToggleCollapse={toggleCollapse}
          mobileOpen={menuOpen} onCloseMobile={closeMenu} />
        <div className="main-col">
          <UpdateBar />
          <Breadcrumbs route={route} />
          <main id="main" className="content" tabIndex={-1}>
            {notice && (
              <div className="notice" role="status">
                {notice} <button className="ghost small" onClick={() => setNotice(null)}>OK</button>
              </div>
            )}
            <Page key={route.screen} user={user} name={name} ticket={route.ticket} query={route.query}
              go={go} />
          </main>
        </div>
      </div>
    </div>
  );
}
