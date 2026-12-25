import { lazy, useEffect, useState } from "react";

export function lazyImport<T extends Awaited<ReturnType<Parameters<typeof lazy>[0]>>["default"]>(
  factory: () => Promise<{ default: T }>,
) {
  return lazy<T>(() =>
    factory().catch((err) => {
      if (reloadForChunkFailure()) {
        return new Promise<{ default: T }>(() => {});
      }
      throw err;
    }),
  );
}

/** Start loading on pointer or focus. The real opening asks again and owns the failure. */
export function warmImport<T>(load: () => Promise<T>): void {
  void load().catch(() => undefined);
}

export interface OnDemand<T> {
  load: () => Promise<T>;
  loaded: () => T | null;
}

/** Code for a control that is already on screen, kept once it has arrived. */
export function onDemand<T>(factory: () => Promise<T>): OnDemand<T> {
  let module: T | null = null;
  return {
    load: async () => (module ??= await factory()),
    loaded: () => module,
  };
}

/**
 * Suspense holds content back for 300 ms after painting its fallback, even when
 * the code is already there, and `lazyImport` answers a failure by reloading the
 * page. An open control instead shows loaded code at once and says what failed.
 * Chromium keeps a failed import until the page is reloaded, so offer that.
 */
export function useOnDemand<T>(code: OnDemand<T>) {
  type State = { status: "pending" | "failed" } | { status: "ready"; module: T };
  const [state, setState] = useState<State>(() => {
    const module = code.loaded();
    return module === null ? { status: "pending" } : { status: "ready", module };
  });
  const waiting = state.status === "pending";
  useEffect(() => {
    if (!waiting) return;
    let current = true;
    code.load().then(
      (module) => current && setState({ status: "ready", module }),
      () => current && setState({ status: "failed" }),
    );
    return () => {
      current = false;
    };
  }, [code, waiting]);
  return state;
}

/** All deferred import paths share one tab-scoped recovery budget. */
function reloadForChunkFailure(): boolean {
  try {
    if (sessionStorage.getItem("chunk-reload")) return false;
    sessionStorage.setItem("chunk-reload", "1");
  } catch {
    // A reload without a persisted latch could repeat indefinitely.
    return false;
  }
  window.location.reload();
  return true;
}

/** Automatic route splitting adds an import boundary outside React.lazy. */
export function recoverRouteChunk(error: Error): void {
  if (
    /Failed to fetch dynamically imported module|Importing a module script failed|error loading dynamically imported module|Failed to load module script|Failed to load chunk/i.test(
      error.message,
    )
  )
    reloadForChunkFailure();
}
