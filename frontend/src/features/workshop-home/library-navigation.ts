import { useSyncExternalStore } from "react";
import { useLocation } from "@tanstack/react-router";
import { useAuth } from "@/lib/auth-context";
import { useLastVaultHref, readVaultView } from "@/lib/last-collection";
import { readStartupPage, STARTUP_PAGE_CHANGED } from "./entry";
import { useWorkshopCollection } from "./collection-read";

function subscribeStartupPage(notify: () => void) {
  window.addEventListener("storage", notify);
  window.addEventListener(STARTUP_PAGE_CHANGED, notify);
  return () => {
    window.removeEventListener("storage", notify);
    window.removeEventListener(STARTUP_PAGE_CHANGED, notify);
  };
}

/** A native open-in-new-tab gesture must keep its explicit Library intent. */
export function useExplicitLibraryHref(href = "/") {
  const { user, verified } = useAuth();
  const startupPage = useSyncExternalStore(
    subscribeStartupPage,
    () => (verified === true && user ? readStartupPage(user.id) : "/"),
    () => "/",
  );
  return href === "/" && startupPage === "/home" ? "/?type=all" : href;
}

export function useWorkshopLibraryReturn() {
  const currentPath = useLocation({ select: ({ pathname }) => pathname });
  const storedHref = useLastVaultHref();
  const { user, verified } = useAuth();
  const { collection } = useWorkshopCollection(false);
  const params = new URLSearchParams();
  if (collection) {
    params.set("c", collection.path);
    params.set("cid", String(collection.id));
  }
  if (verified === true && user && readVaultView(user.id) === "docs") params.set("v", "docs");
  const homeReturn = params.size ? `/?${params}` : "/";
  return useExplicitLibraryHref(currentPath === "/home" ? homeReturn : storedHref);
}
