import { useEffect, useRef, useState } from "react";
import { hashFor } from "../lib/router.js";
import { initials, nextIndex } from "../lib/nav.js";
import Icon from "./Icon.jsx";

/** U1: the account circle (initials) with My profile and Sign out. Keyboard: Enter/Space/ArrowDown opens,
 *  ArrowUp/ArrowDown/Home/End move, Escape closes and puts the focus back on the circle, Tab closes. */
export default function AccountMenu({ user, name, onSignOut }) {
  const [open, setOpen] = useState(false);
  const button = useRef(null);
  const items = useRef([]);
  const box = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    items.current[0]?.focus();
    const outside = (event) => { if (!box.current?.contains(event.target)) setOpen(false); };
    document.addEventListener("mousedown", outside);
    return () => document.removeEventListener("mousedown", outside);
  }, [open]);

  function close(focusButton = true) {
    setOpen(false);
    if (focusButton) button.current?.focus();
  }

  function onMenuKey(event) {
    const list = items.current.filter(Boolean);
    const at = list.indexOf(document.activeElement);
    if (event.key === "Escape") { event.preventDefault(); close(); return; }
    if (event.key === "Tab") { setOpen(false); return; }
    const next = nextIndex(at, event.key, list.length);
    if (next !== at) { event.preventDefault(); list[next]?.focus(); }
  }

  const label = name || user.email;
  return (
    <div className="account" ref={box}>
      <button ref={button} type="button" className="avatar" aria-haspopup="menu" aria-expanded={open}
        aria-label={`Account menu for ${label}`} title={label}
        onClick={() => setOpen(!open)}
        onKeyDown={(e) => { if (e.key === "ArrowDown") { e.preventDefault(); setOpen(true); } }}>
        {initials(name, user.email)}
      </button>
      {open && (
        <div className="menu" role="menu" aria-label="Account" onKeyDown={onMenuKey}>
          <div className="menu-head small">
            <b>{name || "Signed in"}</b>
            <span className="muted">{user.email}</span>
          </div>
          <a role="menuitem" href={hashFor("account")} ref={(el) => { items.current[0] = el; }}
            onClick={() => close(false)}>
            <Icon name="user" /> My profile
          </a>
          <button role="menuitem" type="button" className="menu-item" ref={(el) => { items.current[1] = el; }}
            onClick={() => { setOpen(false); onSignOut(); }}>
            <Icon name="logout" /> Sign out
          </button>
        </div>
      )}
    </div>
  );
}
