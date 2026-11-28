// P2.5 (owner decision Q11): is a newer build deployed than the one this tab runs? Pure helpers (tested in
// tests/version.test.js); components/UpdateBar.jsx does the fetching.

export const CHECK_EVERY_MS = 5 * 60 * 1000;

/** The build id compiled into this tab ("dev" when running under `vite` without a build). */
export function currentBuild() {
  // eslint-disable-next-line no-undef
  return typeof __BUILD_ID__ === "string" ? __BUILD_ID__ : "dev";
}

/** True only when version.json names a DIFFERENT build. A missing file (dev server), a broken answer or the same
 *  id never shows the bar. */
export function isNewerBuild(current, fetched) {
  if (!current || current === "dev") return false;
  const build = fetched && typeof fetched === "object" ? fetched.build : null;
  return typeof build === "string" && build.length > 0 && build !== current;
}

/** The address to ask, with a changing query so no cache can answer. */
export function versionUrl(now = Date.now()) {
  return `/version.json?t=${now}`;
}
