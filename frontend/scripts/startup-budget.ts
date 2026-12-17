/**
 * The compressed bytes a cold visit downloads before its first screen.
 *
 * A phone on a slow link spends most of a cold start receiving code: the
 * document's own assets, the language catalog and the opened route's code,
 * the same files `startup-preload.js` asks for. Each budget below is what one
 * entry screen may cost in English, measured as nginx sends it (gzip level 5).
 * A change that grows a screen past its budget fails here; raise a budget only
 * with the reason in the change that needs it, and lower it when a change frees
 * room, so the headroom stays small.
 *
 * Usage: `pnpm budget:startup` after `pnpm build`.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { gzipSync } from "node:zlib";
import { readStartupManifest, STARTUP_PRELOAD_PATH } from "./startup-preload.ts";

/** Kibibytes each entry screen may download compressed, by a URL that opens it. */
export const STARTUP_BUDGETS_KIB = {
  // The Library, the screen a workshop opens most.
  "/": 540,
  // A Model's page, opened from a link, before its 3D preview's own code.
  "/models/1": 645,
  // A shared Model, opened by someone with no account.
  "/share/token": 490,
} as const satisfies Readonly<Record<string, number>>;
const NGINX_GZIP_LEVEL = 5;

export interface StartupCost {
  path: string;
  kib: number;
  budgetKib: number;
}

/** The asset paths the document itself loads before any script runs. */
export function documentAssets(html: string): string[] {
  const assets = [
    ...html.matchAll(/<script\b[^>]*\btype="module"[^>]*\bsrc="([^"]+)"/g),
    ...html.matchAll(/<link\b[^>]*\brel="(?:modulepreload|stylesheet)"[^>]*\bhref="([^"]+)"/g),
  ].map((match) => match[1]);
  return assets.filter((path) => path.includes("/assets/"));
}

/** What each budgeted screen downloads from a build in `dist`, against its budget. */
export function startupCosts(
  dist: string,
  budgets: Readonly<Record<string, number>> = STARTUP_BUDGETS_KIB,
): StartupCost[] {
  const manifest = readStartupManifest(readFileSync(join(dist, STARTUP_PRELOAD_PATH), "utf8"));
  const initial = documentAssets(readFileSync(join(dist, "index.html"), "utf8"));
  if (initial.length === 0) throw new Error("startup_budget_without_document_assets");
  const catalog = manifest.catalogs.en;
  if (catalog === undefined) throw new Error("startup_budget_without_english_catalog");
  const compressed = new Map<string, number>();
  const size = (path: string) => {
    if (!compressed.has(path))
      compressed.set(
        path,
        gzipSync(readFileSync(join(dist, path)), { level: NGINX_GZIP_LEVEL }).length,
      );
    return compressed.get(path)!;
  };
  return Object.entries(budgets).map(([path, budgetKib]) => {
    const route = manifest.routes.find((candidate) => new RegExp(candidate.pattern).test(path));
    if (route === undefined) throw new Error(`startup_budget_without_route: ${path}`);
    const files = new Set([...initial, ...catalog.scripts, ...route.scripts, ...route.styles]);
    const bytes = [...files].reduce((total, file) => total + size(file), 0);
    return { path, kib: Math.round((bytes / 1024) * 10) / 10, budgetKib };
  });
}

if (import.meta.main) {
  const costs = startupCosts(join(import.meta.dirname, "..", "dist"));
  for (const { path, kib, budgetKib } of costs)
    console.log(`${kib <= budgetKib ? "ok  " : "OVER"} ${path}: ${kib} KiB of ${budgetKib} KiB`);
  if (costs.some(({ kib, budgetKib }) => kib > budgetKib)) process.exitCode = 1;
}
