import { useEffect, useRef, useState } from "react";
import { currentUser, getSession, logout, onSessionChange } from "./lib/api.js";
import { screensFor, startScreen } from "./lib/roles.js";
import ServiceStatus from "./components/ServiceStatus.jsx";
import UpdateBar from "./components/UpdateBar.jsx";
import Login from "./pages/Login.jsx";
import Chat from "./pages/Chat.jsx";
import SupportDesk from "./pages/SupportDesk.jsx";
import Documents from "./pages/Documents.jsx";
import Users from "./pages/Users.jsx";
import Retention from "./pages/Retention.jsx";
import Account from "./pages/Account.jsx";
import DataAdmin from "./pages/DataAdmin.jsx";
import MyProjects from "./pages/MyProjects.jsx";
import MyRequests from "./pages/MyRequests.jsx";
import P2PTickets from "./pages/P2PTickets.jsx";
import Approvals from "./pages/Approvals.jsx";
import MailSimulator from "./pages/MailSimulator.jsx";

const PAGES = {
  chat: Chat, myrequests: MyRequests, desk: SupportDesk, p2ptickets: P2PTickets, documents: Documents,
  users: Users, retention: Retention, dataadmin: DataAdmin, myprojects: MyProjects, account: Account,
  approvals: Approvals, mailsim: MailSimulator,
};

export default function App() {
  const [session, setSession] = useState(getSession());
  const [screen, setScreen] = useState("chat");
  const [notice, setNotice] = useState(null);
  const loginChoice = useRef(null); // "user" or an Admin choice, set by the login page

  useEffect(
    () =>
      onSessionChange((value) => {
        setSession(value);
        if (value && loginChoice.current) {
          // First sign-in only (a token refresh does not move the user).
          const start = startScreen(loginChoice.current, currentUser().roles);
          loginChoice.current = null;
          setScreen(start.screen);
          setNotice(start.notice);
        }
        if (!value) setNotice(null);
      }),
    [],
  );

  const user = session ? currentUser() : null;
  if (!user) return <Login onChoice={(choice) => (loginChoice.current = choice)} />;

  // The menu comes only from the roles in the token, never from the login button.
  const screens = screensFor(user.roles);
  const active = screens.some((s) => s.id === screen) ? screen : screens[0].id;
  const Page = PAGES[active];

  return (
    <div className="shell">
      <UpdateBar />
      <header className="topbar">
        <div className="brand">Finance<span>Flow</span> AI</div>
        <nav>
          {screens.map((s) => (
            <button key={s.id} className={`tab ${s.id === active ? "on" : ""}`} onClick={() => setScreen(s.id)}>
              {s.label}
            </button>
          ))}
        </nav>
        <ServiceStatus />
        <div className="who">
          <span>{user.email}</span>
          <button className="ghost small" onClick={logout}>Sign out</button>
        </div>
      </header>
      <main className="content">
        {notice && (
          <div className="notice" role="status">
            {notice} <button className="ghost small" onClick={() => setNotice(null)}>OK</button>
          </div>
        )}
        <Page key={active} user={user} />
      </main>
    </div>
  );
}
