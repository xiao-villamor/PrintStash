import { lazy } from "react";

export function lazyImport<T extends Awaited<ReturnType<Parameters<typeof lazy>[0]>>["default"]>(
  factory: () => Promise<{ default: T }>,
) {
  return lazy<T>(() =>
    factory().catch((err) => {
      if (!reloadForChunkFailure()) throw err;
      return new Promise<{ default: T }>((_resolve, reject) => {
        globalThis.addEventListener("printstash:code-abandoned", () => reject(err), { once: true });
      });
    }),
  );
}

/** All deferred import paths share the recovery budget `theme-bootstrap.js` keeps for the tab. */
function reloadForChunkFailure(): boolean {
  return !globalThis.dispatchEvent(new Event("printstash:code-lost", { cancelable: true }));
}

/** Automatic route splitting adds an import boundary outside React.lazy. */
export function recoverRouteChunk(error: Error): void {
  if (
    /Failed to fetch dynamically imported module|Importing a module script failed|error loading dynamically imported module|Failed to load module script|Failed to load chunk|Unable to preload CSS/i.test(
      error.message,
    )
  )
    reloadForChunkFailure();
}
