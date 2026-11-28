import { PRODUCT } from "../lib/nav.js";
import { hashFor } from "../lib/router.js";
import AccountMenu from "./AccountMenu.jsx";
import Icon, { Logo } from "./Icon.jsx";
import TicketSearch from "./TicketSearch.jsx";

/** U1: the fixed top bar: menu button (below 900px), logo + ProcureMate (= Home), page title, the global ticket
 *  search, and the account menu. */
export default function TopBar({ title, user, name, onSearch, onSignOut, menuOpen, onMenu }) {
  return (
    <header className="topbar">
      <button type="button" className="icon-btn menu-btn" onClick={onMenu} aria-label="Open the menu"
        aria-expanded={menuOpen} aria-controls="sidebar">
        <Icon name={menuOpen ? "close" : "menu"} />
      </button>
      <a className="brand" href={hashFor("home")} aria-label={`${PRODUCT} home`}>
        <Logo /> <span className="brand-name">{PRODUCT}</span>
      </a>
      <h1 className="page-title">{title}</h1>
      <div className="topbar-search">
        <TicketSearch compact onFind={onSearch} label="Find a ticket from any page" />
      </div>
      <AccountMenu user={user} name={name} onSignOut={onSignOut} />
    </header>
  );
}
