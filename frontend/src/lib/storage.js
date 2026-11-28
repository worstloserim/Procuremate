// U1: small settings kept in the browser (the sidebar collapse). Storage can be missing, full or blocked
// (private mode, policy), so every read and write is wrapped: a problem just means the default is used.
// Never store tokens or personal data here.

function store(storage) {
  try {
    return storage ?? globalThis.localStorage ?? null;
  } catch {
    return null;                                     // reading localStorage itself can throw when it is blocked
  }
}

export function readFlag(key, fallback = false, storage) {
  try {
    const value = store(storage)?.getItem(key);
    if (value === "1") return true;
    if (value === "0") return false;
    return fallback;
  } catch {
    return fallback;
  }
}

export function writeFlag(key, value, storage) {
  try {
    store(storage)?.setItem(key, value ? "1" : "0");
    return true;
  } catch {
    return false;
  }
}

export const SIDEBAR_KEY = "procuremate.sidebar.collapsed";
