import { useEffect, useState } from "react";
import { currentUser, getSession, logout, onSessionChange } from "./lib/api.js";
import { screensFor } from "./lib/roles.js";
import ServiceStatus from "./components/ServiceStatus.jsx";
import Login from "./pages/Login.jsx";
import Chat from "./pages/Chat.jsx";
import SupportDesk from "./pages/SupportDesk.jsx";
import Documents from "./pages/Documents.jsx";
import Users from "./pages/Users.jsx";
import Retention from "./pages/Retention.jsx";
import Account from "./pages/Account.jsx";

const PAGES = { chat: Chat, desk: SupportDesk, documents: Documents, users: Users, retention: Retention, account: Account };

export default function App() {
  const [session, setSession] = useState(getSession());
  const [screen, setScreen] = useState("chat");
  useEffect(() => onSessionChange(setSession), []);

  const user = session ? currentUser() : null;
  if (!user) return <Login />;

  const screens = screensFor(user.roles);
  const active = screens.some((s) => s.id === screen) ? screen : screens[0].id;
  const Page = PAGES[active];

  return (
    <div className="shell">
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
        <Page key={active} user={user} />
      </main>
    </div>
  );
}
