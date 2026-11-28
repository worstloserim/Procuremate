import { useEffect, useRef } from "react";
import { navFor } from "../lib/nav.js";
import { hashFor } from "../lib/router.js";
import Icon from "./Icon.jsx";
import ServiceStatus from "./ServiceStatus.jsx";

/** U1: the left sidebar. Only the pages the roles may open (same rules as the old tabs), grouped in Main, Work
 *  and Admin. collapsed = icons only (desktop). mobileOpen = the slide-in menu below 900px (Escape closes it). */
export default function Sidebar({ roles, active, collapsed, onToggleCollapse, mobileOpen, onCloseMobile }) {
  const sections = navFor(roles);
  const first = useRef(null);

  useEffect(() => {
    if (!mobileOpen) return undefined;
    first.current?.focus();
    const onKey = (event) => { if (event.key === "Escape") onCloseMobile(true); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [mobileOpen, onCloseMobile]);

  let firstLink = true;
  return (
    <>
      {mobileOpen && <div className="backdrop" onClick={() => onCloseMobile(true)} aria-hidden="true" />}
      <aside id="sidebar" className={`sidebar ${collapsed ? "collapsed" : ""} ${mobileOpen ? "open" : ""}`}>
        <nav aria-label="Main navigation">
          {sections.map((section) => (
            <div key={section.id} className="nav-section">
              <h2 className="nav-heading" id={`nav-${section.id}`}>{section.label}</h2>
              <ul aria-labelledby={`nav-${section.id}`}>
                {section.items.map((item) => {
                  const ref = firstLink ? first : undefined;
                  firstLink = false;
                  return (
                    <li key={item.id}>
                      <a ref={ref} href={hashFor(item.id)} className={`nav-item ${item.id === active ? "on" : ""}`}
                        aria-current={item.id === active ? "page" : undefined} title={collapsed ? item.label : undefined}
                        onClick={() => onCloseMobile(false)}>
                        <Icon name={item.icon} />
                        <span className="nav-label">{item.label}</span>
                      </a>
                    </li>
                  );
                })}
              </ul>
            </div>
          ))}
        </nav>
        <div className="sidebar-foot">
          <ServiceStatus compact={collapsed} />
          <button type="button" className="ghost small collapse-btn" onClick={onToggleCollapse}
            aria-label={collapsed ? "Expand the sidebar" : "Collapse the sidebar to icons"}
            aria-expanded={!collapsed} aria-controls="sidebar">
            <Icon name={collapsed ? "expand" : "collapse"} />
            <span className="nav-label">Collapse</span>
          </button>
        </div>
      </aside>
    </>
  );
}
