import { useSyncExternalStore } from "react";
import {
  lastVaultHref,
  readLastCollection,
  readLastView,
  rememberLastCollection,
  rememberLastView,
} from "@printstash/domain/last-collection";
import type { LastView } from "@printstash/domain/last-collection";
import { useAuth } from "@/lib/auth-context";

function useVerifiedVaultUserId() {
  const { user, verified } = useAuth();
  return verified === true ? (user?.id ?? null) : null;
}

function subscribeVaultLocation(onChange: () => void) {
  window.addEventListener("storage", onChange);
  window.addEventListener("printstash:vault-location", onChange);
  return () => {
    window.removeEventListener("storage", onChange);
    window.removeEventListener("printstash:vault-location", onChange);
  };
}

export function useLastVaultHref() {
  const userId = useVerifiedVaultUserId();
  return useSyncExternalStore(
    subscribeVaultLocation,
    () => (userId === null ? "/" : lastVaultHref(userId)),
    () => "/",
  );
}

export function readVaultView(userId: number | null): LastView {
  return userId === null ? "models" : readLastView(userId);
}

export function rememberVaultCollection(userId: number, path: string | null) {
  rememberLastCollection(path, userId);
  window.dispatchEvent(new Event("printstash:vault-location"));
}

export function discardRejectedVaultCollection(userId: number, path: string) {
  if (readLastCollection(userId) === path) rememberVaultCollection(userId, null);
}

export function rememberVaultView(userId: number, view: LastView) {
  rememberLastView(view, userId);
  window.dispatchEvent(new Event("printstash:vault-location"));
}
