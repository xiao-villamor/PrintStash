export const LAST_COLLECTION_STORAGE_KEY = "printstash.last.collection";
export const LAST_VIEW_STORAGE_KEY = "printstash.last.view";

/** Which tab of the vault the user last had open. */
export type LastView = "models" | "docs";

/**
 * The store the remembered vault context lives in, or null when there is none:
 * a server render, or a browser that refuses storage access outright.
 */
function contextStore(): Storage | null {
  if (!("localStorage" in globalThis)) return null;
  try {
    return globalThis.localStorage;
  } catch {
    return null;
  }
}

/** Decode a persisted view string; anything we did not write reads as the model grid. */
function parseLastView(raw: string | null): LastView {
  return raw === "docs" ? "docs" : "models";
}

function scopedKey(key: string, userId: number | undefined) {
  return userId === undefined ? key : `${key}.${userId}`;
}

export function rememberLastCollection(path: string | null, userId?: number): void {
  const store = contextStore();
  if (store === null) return;
  try {
    const key = scopedKey(LAST_COLLECTION_STORAGE_KEY, userId);
    if (path) store.setItem(key, path);
    else store.removeItem(key);
  } catch {
    // Best-effort context restoration when browser storage is unavailable.
  }
}

export function readLastCollection(userId?: number): string | null {
  const store = contextStore();
  if (store === null) return null;
  try {
    return store.getItem(scopedKey(LAST_COLLECTION_STORAGE_KEY, userId)) || null;
  } catch {
    return null;
  }
}

export function rememberLastView(view: LastView, userId?: number): void {
  const store = contextStore();
  if (store === null) return;
  try {
    store.setItem(scopedKey(LAST_VIEW_STORAGE_KEY, userId), view);
  } catch {
    // Best-effort context restoration when browser storage is unavailable.
  }
}

export function readLastView(userId?: number): LastView {
  const store = contextStore();
  if (store === null) return "models";
  try {
    return parseLastView(store.getItem(scopedKey(LAST_VIEW_STORAGE_KEY, userId)));
  } catch {
    return "models";
  }
}

export function lastVaultHref(userId?: number): string {
  const parts: string[] = [];
  const path = readLastCollection(userId);
  if (path) parts.push(`c=${encodeURIComponent(path)}`);
  const view = readLastView(userId);
  if (view !== "models") parts.push(`v=${view}`);
  return parts.length ? `/?${parts.join("&")}` : "/";
}
