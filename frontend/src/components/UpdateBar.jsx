import { useEffect, useState } from "react";
import { CHECK_EVERY_MS, currentBuild, isNewerBuild, versionUrl } from "../lib/version.js";

/** P2.5 (owner decision Q11): a tab opened before a deploy keeps running the old app (the P2.4 manual test showed
 *  a raw "PO_ON_HOLD" label and no PO panel in such a tab). This bar tells the user to reload. Checked every
 *  5 minutes and when the tab gets focus again; any error is ignored (the bar simply does not show). */
export default function UpdateBar() {
  const [newer, setNewer] = useState(false);

  useEffect(() => {
    let stopped = false;
    async function check() {
      try {
        const response = await fetch(versionUrl(), { cache: "no-store" });
        if (!response.ok) return;
        const fetched = await response.json();
        if (!stopped && isNewerBuild(currentBuild(), fetched)) setNewer(true);
      } catch {
        // offline, dev server without version.json, ...: no bar
      }
    }
    check();
    const timer = setInterval(check, CHECK_EVERY_MS);
    window.addEventListener("focus", check);
    return () => {
      stopped = true;
      clearInterval(timer);
      window.removeEventListener("focus", check);
    };
  }, []);

  if (!newer) return null;
  return (
    <div className="update-bar" role="status">
      A new version of ProcureMate is available.
      <button className="small" onClick={() => window.location.reload()}>Reload</button>
    </div>
  );
}
