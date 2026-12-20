import { useSyncExternalStore } from "react";
import {
  type LastView,
  parseLastCollection,
  parseLastView,
  vaultHref,
  vaultLocationKeys,
} from "@printstash/domain/last-collection";
import { useAuth } from "@/lib/auth-context";

const ROOT_HREF = vaultHref(null, null);
const VAULT_LOCATION_CHANGED = "printstash:vault-location";

function readPreference(key: string): string | null {
  try {
    return globalThis.localStorage?.getItem(key) ?? null;
  } catch {
    return null;
  }
}

function writePreference(key: string, value: string | null): void {
  try {
    if (value === null) globalThis.localStorage?.removeItem(key);
    else globalThis.localStorage?.setItem(key, value);
  } catch {
    // Navigation still works when the browser refuses persistence.
  }
}

export function rememberLastCollection(path: string | null, userId?: number): void {
  writePreference(vaultLocationKeys(userId).collection, parseLastCollection(path));
}

export function readLastCollection(userId?: number): string | null {
  return parseLastCollection(readPreference(vaultLocationKeys(userId).collection));
}

export function rememberLastView(view: LastView, userId?: number): void {
  writePreference(vaultLocationKeys(userId).view, view);
}

export function readLastView(userId?: number): LastView {
  return parseLastView(readPreference(vaultLocationKeys(userId).view));
}

export function lastVaultHref(userId?: number): string {
  const keys = vaultLocationKeys(userId);
  return vaultHref(readPreference(keys.collection), readPreference(keys.view));
}

function useVerifiedVaultUserId() {
  const { user, verified } = useAuth();
  return verified === true ? (user?.id ?? null) : null;
}

function subscribeVaultLocation(onChange: () => void) {
  window.addEventListener("storage", onChange);
  window.addEventListener(VAULT_LOCATION_CHANGED, onChange);
  return () => {
    window.removeEventListener("storage", onChange);
    window.removeEventListener(VAULT_LOCATION_CHANGED, onChange);
  };
}

export function useLastVaultHref() {
  const userId = useVerifiedVaultUserId();
  return useSyncExternalStore(
    subscribeVaultLocation,
    () => (userId === null ? ROOT_HREF : lastVaultHref(userId)),
    () => ROOT_HREF,
  );
}

export function readVaultView(userId: number | null): LastView {
  return userId === null ? parseLastView(null) : readLastView(userId);
}

export function rememberVaultCollection(userId: number, path: string | null) {
  rememberLastCollection(path, userId);
  window.dispatchEvent(new Event(VAULT_LOCATION_CHANGED));
}

export function discardRejectedVaultCollection(userId: number, path: string) {
  if (readLastCollection(userId) === path) rememberVaultCollection(userId, null);
}

export function rememberVaultView(userId: number, view: LastView) {
  rememberLastView(view, userId);
  window.dispatchEvent(new Event(VAULT_LOCATION_CHANGED));
}
