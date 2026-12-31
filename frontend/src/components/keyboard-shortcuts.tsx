import { useEffect, useId, useRef, useState } from "react";
import { X } from "lucide-react";
import { CodeUnavailable } from "@/components/code-unavailable";
import { keyboardHelp } from "@/components/keyboard-help-loader";
import { ModalShell } from "@/components/ui/modal";
import { Skeleton } from "@/components/ui/skeleton";
import { useCollectionsPane } from "@/lib/collections-pane-context";
import { useMediaQuery } from "@/lib/use-media-query";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import { useUiLocale } from "@/lib/i18n";
import { useOnDemand } from "@/lib/lazy-component";
import { uiText } from "@/lib/locale";
import { undoLastChange } from "@/lib/toast";
import {
  cancelCollectionRename,
  CLOSE_SEARCH_SUGGESTIONS,
  isTypingTarget,
  keyboardOverlayOpen,
  modalOverlayOpen,
  OPEN_KEYBOARD_SHORTCUTS,
  OUTLINER_KEYBOARD_ROW,
  pendingCollectionRename,
  requestCollectionRename,
} from "@/lib/keyboard-commands";

export function KeyboardShortcuts() {
  useUiLocale();
  const pathname = usePathname();
  const params = useSearchParams();
  const router = useRouter();
  const pane = useCollectionsPane();
  const desktop = useMediaQuery("(min-width: 768px)");
  const [open, setOpen] = useState(false);
  const titleId = useId();
  const [focusRequest, requestFocus] = useState<{ token: number; kind: "search" | "collections" }>({
    token: 0,
    kind: "collections",
  });
  const handledFocus = useRef(0);
  useEffect(() => {
    const show = () => setOpen(true);
    window.addEventListener(OPEN_KEYBOARD_SHORTCUTS, show);
    return () => window.removeEventListener(OPEN_KEYBOARD_SHORTCUTS, show);
  }, []);
  useEffect(() => {
    const pending = pendingCollectionRename();
    if (
      pending &&
      `${pathname}${window.location.search}` !== pending.sourceHref &&
      (pathname !== "/" || params.get("c") !== pending.path)
    )
      cancelCollectionRename();
  }, [pathname, params]);
  useEffect(() => {
    if (
      !focusRequest.token ||
      handledFocus.current === focusRequest.token ||
      !pane?.open ||
      pane.mode !== focusRequest.kind
    )
      return;
    const host = document.querySelector<HTMLElement>("[data-collections-pane]");
    if (!host) return;
    let observer: MutationObserver | null = null;
    let cancelled = false;
    const stop = () => {
      cancelled = true;
      observer?.disconnect();
      handledFocus.current = focusRequest.token;
    };
    function focus() {
      if (cancelled || !host) return;
      const target =
        focusRequest.kind === "search"
          ? host.querySelector<HTMLElement>("[data-shell-panel-search]")
          : (host.querySelector<HTMLElement>('[data-outliner-collection][aria-selected="true"]') ??
            host.querySelector<HTMLElement>("[data-outliner-match]") ??
            host.querySelector<HTMLElement>(OUTLINER_KEYBOARD_ROW));
      if (target) {
        target.focus({ preventScroll: focusRequest.kind === "search" });
        if (document.activeElement === target) stop();
      }
    }
    observer = new MutationObserver(focus);
    observer.observe(host, { childList: true, subtree: true });
    host.addEventListener("input", stop, true);
    const frame = requestAnimationFrame(focus);
    return () => {
      cancelled = true;
      cancelAnimationFrame(frame);
      observer?.disconnect();
      host.removeEventListener("input", stop, true);
    };
  }, [focusRequest, pane?.open, pane?.mode]);
  useEffect(() => {
    function focusSearch() {
      const folderSearch = Array.from(
        document.querySelectorAll<HTMLInputElement>("[data-library-search]"),
      ).find((element) => element.getClientRects().length > 0);
      if (folderSearch) {
        folderSearch.focus();
        folderSearch.select();
        return;
      }
      if (desktop && pane) {
        pane.showSearch();
        requestFocus((value) => ({ token: value.token + 1, kind: "search" }));
      } else {
        const input = Array.from(
          document.querySelectorAll<HTMLInputElement>("[data-model-search]"),
        ).find((element) => element.getClientRects().length > 0);
        if (input) input.focus();
        else router.push("/search");
      }
    }
    function keydown(event: KeyboardEvent) {
      if (
        event.defaultPrevented ||
        event.isComposing ||
        event.repeat ||
        event.getModifierState("AltGraph")
      )
        return;
      const modified = event.metaKey || event.ctrlKey;
      const typing = isTypingTarget(event.target);
      if (open && !typing && !modified && !event.altKey && event.key === "?") {
        event.preventDefault();
        setOpen(false);
        return;
      }
      if (modalOverlayOpen()) return;
      if (modified && !event.altKey && pane) {
        if (event.code === "KeyB" && !event.shiftKey) {
          event.preventDefault();
          window.dispatchEvent(new Event(CLOSE_SEARCH_SUGGESTIONS));
          if (pane.open && document.activeElement?.closest("[data-collections-pane]"))
            document
              .querySelector<HTMLButtonElement>('header [aria-controls="collections-pane"]')
              ?.focus({ preventScroll: true });
          if (desktop && !pane.open && pane.mode === "collections")
            requestFocus((value) => ({ token: value.token + 1, kind: "collections" }));
          pane.toggle();
          return;
        }
        if (event.code === "KeyE" && event.shiftKey) {
          event.preventDefault();
          window.dispatchEvent(new Event(CLOSE_SEARCH_SUGGESTIONS));
          pane.showCollections();
          requestFocus((value) => ({ token: value.token + 1, kind: "collections" }));
          return;
        }
        if (event.code === "KeyF" && event.shiftKey) {
          event.preventDefault();
          window.dispatchEvent(new Event(CLOSE_SEARCH_SUGGESTIONS));
          focusSearch();
          return;
        }
        if (event.code === "KeyZ" && !event.shiftKey && !typing && undoLastChange()) {
          event.preventDefault();
          return;
        }
      }
      if (keyboardOverlayOpen()) return;
      if (typing || modified || event.altKey) return;
      if (event.key === "/") {
        event.preventDefault();
        focusSearch();
        return;
      }
      if (event.key === "?") {
        event.preventDefault();
        setOpen(true);
        return;
      }
      if (
        event.key === "Escape" &&
        /^\/(models|multipart-models|documents)\/\d+\/?$/.test(pathname)
      ) {
        const back = document.querySelector<HTMLAnchorElement>("header [data-shell-back]");
        if (back) {
          event.preventDefault();
          back.click();
        }
        return;
      }
      if (event.key === "F2") {
        const target = event.target instanceof HTMLElement ? event.target : null;
        if (target?.closest("article, tr, #model-drawer, [data-outliner-entry]")) return;
        const path = document.querySelector<HTMLElement>("header[data-current-collection]")?.dataset
          .currentCollection;
        if (!path) return;
        event.preventDefault();
        requestCollectionRename(path);
        if (pathname !== "/") {
          const back = document.querySelector<HTMLAnchorElement>("header [data-shell-back]");
          if (back && new URL(back.href).searchParams.get("c") === path) back.click();
          else router.push(`/?${new URLSearchParams({ c: path })}`);
        }
      }
    }
    window.addEventListener("keydown", keydown);
    return () => window.removeEventListener("keydown", keydown);
  }, [open, pane, pathname, router, desktop]);
  return (
    <ModalShell
      open={open}
      onClose={() => setOpen(false)}
      labelledBy={titleId}
      className="keyboard-help flex max-h-[calc(100dvh-48px)] w-160 max-w-[calc(100vw-48px)] flex-col overflow-hidden rounded-lg border border-border bg-card"
    >
      <div className="flex shrink-0 items-center gap-2 border-b border-border pb-5 pl-6 pr-4.5 pt-6">
        <h2 id={titleId} className="min-w-0 flex-1 text-lg font-semibold leading-snug">
          {uiText("Keyboard shortcuts")}
        </h2>
        <button
          type="button"
          aria-label={uiText("Close keyboard shortcuts")}
          onClick={() => setOpen(false)}
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <X className="h-4 w-4" aria-hidden />
        </button>
      </div>
      <KeyboardHelpBody />
    </ModalShell>
  );
}

function KeyboardHelpBody() {
  const code = useOnDemand(keyboardHelp);
  if (code.status === "failed") return <CodeUnavailable />;
  if (code.status === "ready") return <code.module.KeyboardHelp />;
  return (
    <div aria-busy="true" className="px-6 py-6">
      <Skeleton className="h-64 w-full" />
    </div>
  );
}
