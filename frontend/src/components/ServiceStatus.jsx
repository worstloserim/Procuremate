import { useEffect, useState } from "react";
import { serviceHealth } from "../lib/api.js";

const NAMES = { identity: "Identity", knowledge: "Knowledge", chat: "Chat", support: "Support", p2p: "P2P" };
const CHECK_EVERY_MS = 30000;

/** One dot per backend service, from its /health/ready. */
export default function ServiceStatus() {
  const [status, setStatus] = useState({});

  useEffect(() => {
    let alive = true;
    async function check() {
      const entries = await Promise.all(Object.keys(NAMES).map(async (s) => [s, await serviceHealth(s)]));
      if (alive) setStatus(Object.fromEntries(entries));
    }
    check();
    const timer = setInterval(check, CHECK_EVERY_MS);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, []);

  return (
    <div className="services">
      {Object.entries(NAMES).map(([key, label]) => (
        <span key={key} className={`dot ${status[key] ?? "unknown"}`} title={`${label}: ${status[key] ?? "checking"}`}>
          {label}
        </span>
      ))}
    </div>
  );
}
