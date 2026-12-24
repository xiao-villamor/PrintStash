import theme from "./theme.css?inline";
import launcherStyle from "./launcher.css?inline";
import panelStyle from "./marketplace-panel.css?inline";
import { launcherButton, positionLauncher } from "./launcher.ts";
import {
  applyTheme,
  defaultLauncherPreferences,
  type LauncherPreferencesOwner,
} from "./launcher-preferences.ts";

import { MARKETPLACE_ORIGINS, sourceFileId, sourcePublication } from "./source-providers.ts";
export { MARKETPLACE_ORIGINS } from "./source-providers.ts";
/** Keep the review across subpages unless the visitor chose another file. */
function publicationKey(url: string): string | null {
  const publication = sourcePublication(url);
  return publication
    ? JSON.stringify([publication.code, publication.itemId, sourceFileId(url)])
    : null;
}

export function marketplaceOrigin(url: string): string | null {
  try {
    const origin = `${new URL(url).origin}/*`;
    return MARKETPLACE_ORIGINS.includes(origin) ? origin : null;
  } catch {
    return null;
  }
}

/**
 * Hide the frame when its exit transition ends, or at once when nothing
 * animates (reduced motion). The returned function cancels a pending hide, so
 * reopening mid-exit retargets from the visible pose.
 */
function hideAfterExit(frame: HTMLIFrameElement): () => void {
  const view = frame.ownerDocument.defaultView;
  const longest = view?.matchMedia?.("(prefers-reduced-motion: reduce)").matches
    ? 0
    : Math.max(
        0,
        ...(view?.getComputedStyle(frame).transitionDuration ?? "")
          .split(",")
          .map((value) => Number.parseFloat(value) * (value.trim().endsWith("ms") ? 1 : 1000))
          .filter(Number.isFinite),
      );
  if (longest === 0) {
    frame.hidden = true;
    return () => {};
  }
  const done = new AbortController();
  const hide = () => {
    done.abort();
    frame.hidden = true;
  };
  frame.addEventListener("transitionend", (event) => event.target === frame && hide(), {
    signal: done.signal,
  });
  // A transition that never starts sends no transitionend.
  const timer = setTimeout(hide, longest + EXIT_GRACE_MS);
  done.signal.addEventListener("abort", () => clearTimeout(timer));
  return () => done.abort();
}

/** Covers a frame that finishes after the computed transition time. */
const EXIT_GRACE_MS = 50;

/** Hide the iframe without destroying its extension-owned transfer controller. */
export function mountMarketplacePanel(
  url: string,
  preferences: LauncherPreferencesOwner,
  currentPage = () => location.href,
): void {
  if (document.getElementById("printstash-capture-panel")) return;
  const host = document.createElement("div");
  host.id = "printstash-capture-panel";
  host.hidden = true;
  const shadow = host.attachShadow({ mode: "open" });
  const style = document.createElement("style");
  style.textContent = theme + launcherStyle + panelStyle;
  const shell = document.createElement("div");
  shell.className = "shell";
  const button = launcherButton(new URL("/icon.svg", url).href);
  button.setAttribute("aria-controls", "printstash-import-frame");
  button.setAttribute("aria-expanded", "false");
  const createFrame = () => {
    const created = document.createElement("iframe");
    created.id = "printstash-import-frame";
    created.title = "PrintStash import panel";
    created.hidden = true;
    created.dataset.state = "closed";
    return created;
  };
  let frame = createFrame();
  // The publication the frame read when it loaded, and whether it is importing.
  let framePublication: string | null = null;
  let frameBusy = false;
  const isOpen = () => frame.dataset.state === "open";
  let settleExit: (() => void) | null = null;
  // Marketplaces change publication without loading a document. A frame reads
  // its publication once, so one left behind would import into the old Model.
  // A running import keeps its frame: removing it would stop the transfer.
  const discardLeftBehind = () => {
    const current = publicationKey(currentPage());
    if (!frame.hasAttribute("src") || frameBusy || !current || current === framePublication) return;
    settleExit?.();
    const next = createFrame();
    frame.replaceWith(next);
    frame = next;
    button.setAttribute("aria-expanded", "false");
    button.setAttribute("aria-label", "Import to PrintStash");
  };
  const load = () => {
    discardLeftBehind();
    if (frame.hasAttribute("src")) return;
    framePublication = publicationKey(currentPage());
    frame.src = url;
  };
  const setOpen = (open: boolean, restoreFocus = true) => {
    if (open) load();
    settleExit?.();
    if (open) {
      frame.inert = false;
      if (frame.hidden) {
        frame.hidden = false;
        // Commit the closed pose so the entrance animates from it.
        frame.getBoundingClientRect();
      }
      frame.dataset.state = "open";
    } else {
      frame.dataset.state = "closed";
      // Closed panels stop taking input at once; they hide when the exit ends.
      frame.inert = true;
      settleExit = hideAfterExit(frame);
    }
    button.setAttribute("aria-expanded", String(open));
    button.setAttribute("aria-label", open ? "Close PrintStash panel" : "Import to PrintStash");
    if (!open && restoreFocus) button.focus();
  };
  // Some marketplaces stop every click in the capture phase before it reaches
  // this shadow root (Cults3D does). The gestures that produce a click still
  // arrive, so one that ends without its click activates the launcher itself.
  let clickExpected = false;
  let pressed = false;
  const activate = () => {
    clickExpected = false;
    setOpen(!isOpen());
  };
  const expectClick = (gesture: Event) => {
    clickExpected = true;
    // A browser dispatches the click in the same task as the gesture.
    setTimeout(() => clickExpected && !gesture.defaultPrevented && activate(), 0);
  };
  button.addEventListener("click", activate);
  button.addEventListener("pointerenter", () => {
    if (!isOpen()) load();
  });
  button.addEventListener("pointerdown", (event) => {
    pressed = event.button === 0;
  });
  button.addEventListener("pointerleave", () => {
    pressed = false;
  });
  button.addEventListener("pointerup", (event) => {
    if (pressed && event.button === 0) expectClick(event);
    pressed = false;
  });
  button.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.repeat) expectClick(event);
  });
  button.addEventListener("keyup", (event) => {
    if (event.key === " ") expectClick(event);
  });
  shadow.addEventListener("keydown", (event) => {
    if (event instanceof KeyboardEvent && event.key === "Escape" && isOpen()) {
      event.preventDefault();
      setOpen(false);
    }
  });

  const extension = new URL(url);
  const listeners = new AbortController();
  window.addEventListener(
    "message",
    (event: MessageEvent) => {
      // The page cannot impersonate the extension frame.
      if (
        event.source !== frame.contentWindow ||
        event.origin !== `${extension.protocol}//${extension.host}`
      )
        return;
      if (event.data?.type === "printstash-hide-panel") setOpen(false);
      if (event.data?.type === "printstash-panel-busy") frameBusy = event.data.busy === true;
      // The toolbar replaced the connection. Let the retired view explain
      // what changed, then read the new connection on the next open.
      if (event.data?.type === "printstash-panel-reset") framePublication = null;
    },
    { signal: listeners.signal },
  );

  let settings = defaultLauncherPreferences();
  function apply() {
    discardLeftBehind();
    const page = currentPage();
    const origin = marketplaceOrigin(page);
    host.hidden =
      !settings.enabled || !origin || !sourcePublication(page) || settings.hiddenSites.has(origin);
    if (host.hidden) setOpen(false, false);
    applyTheme(host, settings.theme);
    positionLauncher(shell, settings.corner, settings.variant);
  }
  const unsubscribe = preferences.subscribe((value) => {
    settings = value;
    apply();
  }, apply);
  window.navigation?.addEventListener("currententrychange", apply, { signal: listeners.signal });
  window.addEventListener("popstate", apply, { signal: listeners.signal });
  window.addEventListener(
    "pagehide",
    (event) => {
      if (event.persisted) return;
      listeners.abort();
      unsubscribe();
    },
    { signal: listeners.signal },
  );

  shell.append(frame, button);
  shadow.append(style, shell);
  document.documentElement.append(host);
}
