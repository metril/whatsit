const FLAG = "whatsit.reloaded";

/** Reloads the page once per browser tab session, so a stale-file error can't loop. Photos wait in IndexedDB and survive it. */
export function reloadOnce(go: () => void = () => location.reload()): boolean {
  try {
    if (sessionStorage.getItem(FLAG)) return false;
    sessionStorage.setItem(FLAG, "1");
  } catch {
    return false; // no storage, no guard: don't risk a loop
  }
  go();
  return true;
}

/** A page loaded fine, so the next stale-file error may reload again. */
export function clearReloadGuard() {
  try {
    sessionStorage.removeItem(FLAG);
  } catch {
    /* no storage: nothing to clear */
  }
}
