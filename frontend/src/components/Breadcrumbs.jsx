import { breadcrumbs } from "../lib/nav.js";
import { hashFor } from "../lib/router.js";

/** U1: "P2P tickets › RT0002534" under the top bar on inner pages (nothing on Home). */
export default function Breadcrumbs({ route }) {
  const crumbs = breadcrumbs(route);
  if (crumbs.length === 0) return null;
  return (
    <nav className="crumbs" aria-label="Breadcrumb">
      <ol>
        {crumbs.map((c, i) => (
          <li key={c.label}>
            {i < crumbs.length - 1
              ? <a href={hashFor(c.screen, c.ticket)}>{c.label}</a>
              : <span aria-current="page">{c.label}</span>}
          </li>
        ))}
      </ol>
    </nav>
  );
}
