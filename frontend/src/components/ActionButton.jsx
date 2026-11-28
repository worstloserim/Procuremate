import { useMemo, useRef, useState } from "react";
import { WORKING, singleFlight } from "../lib/busy.js";

/** U1: a button for an action that sends a request. While onClick's promise runs it shows "Working...",
 *  is disabled and has aria-busy, and a second click is ignored. It never changes what onClick sends:
 *  it calls the same function with the same event. Other props (className, disabled, title…) pass through. */
export default function ActionButton({ onClick, children, disabled, busyLabel = WORKING, type = "button", ...rest }) {
  const [working, setWorking] = useState(false);
  const latest = useRef(onClick);
  latest.current = onClick;                        // the newest handler, but ONE guard for the button's life
  const run = useMemo(() => singleFlight((event) => latest.current?.(event), setWorking), []);
  return (
    <button {...rest} type={type} disabled={disabled || working} aria-busy={working || undefined}
      onClick={(event) => run(event)}>
      {working ? busyLabel : children}
    </button>
  );
}
