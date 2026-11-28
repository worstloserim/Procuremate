// U1: the double-click guard behind ActionButton. It never changes WHAT is sent: it calls the same function
// with the same arguments, once at a time. A second click while the first request runs is ignored.

/** wrap(fn, onBusy) -> a function that runs fn once at a time; onBusy(true/false) tells the button. */
export function singleFlight(fn, onBusy = () => {}) {
  let running = false;
  return async (...args) => {
    if (running) return undefined;
    running = true;
    onBusy(true);
    try {
      return await fn(...args);
    } finally {
      running = false;
      onBusy(false);
    }
  };
}

export const WORKING = "Working...";
