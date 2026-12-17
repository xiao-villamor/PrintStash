/**
 * Start the entry screen's code and language catalog with the document.
 *
 * The app's entry imports the shell, so nothing the router or the locale
 * loader asks for is requested until the whole shell has arrived and run: on
 * a slow phone link the language catalog and the route's own code then queue
 * behind it for seconds. The build knows which files each route and each
 * catalog needs. It writes them into a small classic script that the document
 * runs at once, before any module, and that preloads the files for the URL
 * being opened and the language stored for it. Preloaded modules are fetched
 * but not run, so the app still decides what runs and when.
 *
 * Routes come from the route files: the router's generator keeps the id in
 * each `createFileRoute` call equal to the file, and the id spells the URL
 * (pathless `_layout` segments, non-nested `segment_`, `$param` and `$`). A
 * route file whose id or split component cannot be read fails the build, so
 * the script never preloads for a route table it misreads.
 */
import { readFileSync } from "node:fs";
import type { Plugin } from "vite";

/** What the manifest reads of a built chunk; rolldown's output chunks have it. */
export interface BuiltChunk {
  type: "chunk";
  fileName: string;
  isEntry: boolean;
  moduleIds: readonly string[];
  imports: readonly string[];
  viteMetadata?: { importedCss: ReadonlySet<string> };
}
export type BuiltBundle = Readonly<Record<string, BuiltChunk | { type: "asset" }>>;

export const STARTUP_PRELOAD_PATH = "/startup-preload.js";
/** The locale `src/lib/locale.ts` stores the choice under, and its fallback. */
const LOCALE_STORAGE_KEY = "printstash.locale";
const DEFAULT_LOCALE = "en";
const SPLIT_COMPONENT = "?tsr-split=component";

/** What one URL or one catalog needs before it can render, by served path. */
export interface StartupFiles {
  scripts: string[];
  styles: string[];
}
export interface StartupRoute extends StartupFiles {
  /** Anchored pattern of the pathnames the route renders. */
  pattern: string;
}
export interface StartupManifest {
  catalogs: Record<string, StartupFiles>;
  /** Most specific first, so the first pattern that matches is the route. */
  routes: StartupRoute[];
}

/** A route file as the build saw it: its id and its split component's module. */
export interface RouteSource {
  id: string;
  component: string | null;
  /** Modules the route file itself imports on demand: its page. */
  lazyImports: readonly string[];
}

interface RouteMatch {
  pattern: string;
  splat: boolean;
  statics: number;
  segments: number;
}

const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** The pathnames a route id renders, and how specific it is. */
export function routeMatch(id: string): RouteMatch {
  const segments = id
    .split("/")
    .filter((segment) => segment !== "" && !segment.startsWith("_"))
    .map((segment) => (segment.endsWith("_") ? segment.slice(0, -1) : segment));
  let pattern = "";
  let splat = false;
  let statics = 0;
  for (const segment of segments) {
    if (segment === "$") {
      splat = true;
      pattern += "(?:/.*)?";
    } else if (segment.startsWith("$")) pattern += "/[^/]+";
    else {
      statics += 1;
      pattern += `/${escape(segment)}`;
    }
  }
  return { pattern: `^${pattern}/?$`, splat, statics, segments: segments.length };
}

/** Whether a route id is a layout of another, by whole segments. An index route encloses none. */
const encloses = (parent: string, child: string) =>
  parent !== child &&
  (parent === "__root__" || (!parent.endsWith("/") && child.startsWith(`${parent}/`)));

/** A layout is never a destination of its own; only the routes it wraps are. */
function isLayout(id: string, ids: readonly string[]) {
  return ids.some((other) => encloses(id, other));
}

function chunkOf(bundle: BuiltBundle, module: string): BuiltChunk {
  for (const output of Object.values(bundle))
    if (output.type === "chunk" && output.moduleIds.includes(module)) return output;
  throw new Error(`startup_preload_module_without_chunk: ${module}`);
}

/** The chunks and stylesheets a set of chunks needs, minus what is already loaded. */
function closure(
  bundle: BuiltBundle,
  roots: readonly BuiltChunk[],
  base: string,
  loaded: ReadonlySet<string>,
): StartupFiles {
  const seen = new Set<string>();
  const styles = new Set<string>();
  const queue = [...roots];
  while (queue.length > 0) {
    const chunk = queue.shift()!;
    if (seen.has(chunk.fileName) || loaded.has(chunk.fileName)) continue;
    seen.add(chunk.fileName);
    for (const css of chunk.viteMetadata?.importedCss ?? []) styles.add(css);
    for (const name of chunk.imports) {
      const imported = bundle[name];
      if (imported?.type === "chunk") queue.push(imported);
    }
  }
  return {
    scripts: [...seen].map((name) => base + name),
    styles: [...styles].map((name) => base + name),
  };
}

/** The files each route and each catalog needs beyond what the document already loads. */
export function startupManifest(
  bundle: BuiltBundle,
  routes: readonly RouteSource[],
  catalogs: Readonly<Record<string, string>>,
  base: string,
): StartupManifest {
  const entry = Object.values(bundle).find(
    (output): output is BuiltChunk => output.type === "chunk" && output.isEntry,
  );
  if (entry === undefined) throw new Error("startup_preload_without_entry");
  const initial = closure(bundle, [entry], "", new Set());
  const loaded = new Set(initial.scripts);
  const ids = routes.map((route) => route.id);
  const destinations = routes
    .filter((route) => !isLayout(route.id, ids))
    .map((route) => {
      const chain = routes.filter((other) => other === route || encloses(other.id, route.id));
      const modules = chain.flatMap((other) =>
        other.component === null ? [] : [other.component, ...other.lazyImports],
      );
      const files = closure(
        bundle,
        modules.map((module) => chunkOf(bundle, module)),
        base,
        loaded,
      );
      return { ...routeMatch(route.id), ...files };
    })
    .sort(
      (a, b) =>
        Number(a.splat) - Number(b.splat) || b.statics - a.statics || b.segments - a.segments,
    );
  return {
    catalogs: Object.fromEntries(
      Object.entries(catalogs).map(([locale, module]) => [
        locale,
        closure(bundle, [chunkOf(bundle, module)], base, loaded),
      ]),
    ),
    routes: destinations.map(({ pattern, scripts, styles }) => ({ pattern, scripts, styles })),
  };
}

/** The manifest a built `startup-preload.js` carries. */
export function readStartupManifest(script: string): StartupManifest {
  const json = /^ {2}const manifest = (\{.*\});$/m.exec(script)?.[1];
  if (json === undefined) throw new Error("startup_preload_without_manifest");
  // SAFETY: startupPreloadScript wrote this JSON from a StartupManifest.
  return JSON.parse(json) as StartupManifest;
}

/** The classic script the document runs before any module. */
export function startupPreloadScript(manifest: StartupManifest): string {
  return `(() => {
  const manifest = ${JSON.stringify(manifest).replaceAll("<", "\\u003c")};
  let locale = ${JSON.stringify(DEFAULT_LOCALE)};
  try { locale = localStorage.getItem(${JSON.stringify(LOCALE_STORAGE_KEY)}) || locale; } catch {}
  const catalog = manifest.catalogs[locale] || manifest.catalogs[${JSON.stringify(DEFAULT_LOCALE)}];
  const route = manifest.routes.find((candidate) => new RegExp(candidate.pattern).test(location.pathname));
  for (const files of route ? [catalog, route] : [catalog]) {
    for (const href of files.scripts) add("modulepreload", href);
    for (const href of files.styles) add("preload", href, "style");
  }
  function add(rel, href, as) {
    const link = document.createElement("link");
    link.rel = rel;
    if (as) link.setAttribute("as", as);
    link.setAttribute("crossorigin", "");
    link.href = href;
    document.head.append(link);
  }
})();
`;
}

/** The id `createFileRoute` names in a route file, or null for the root route. */
export function routeId(source: string, file: string): string {
  if (/\bcreateRootRoute\b/.test(source)) return "__root__";
  const id = /\bcreateFileRoute\(\s*["']([^"']+)["']\s*\)/.exec(source)?.[1];
  if (id === undefined) throw new Error(`startup_preload_route_without_id: ${file}`);
  return id;
}

export function startupPreload(): Plugin {
  let base = "/";
  return {
    name: "printstash-startup-preload",
    configResolved(config) {
      base = config.base;
    },
    configureServer(server) {
      // The dev server serves source modules on demand; there is nothing to preload.
      server.middlewares.use((request, response, next) => {
        if (request.url?.split("?")[0] !== STARTUP_PRELOAD_PATH) return next();
        response.setHeader("Content-Type", "text/javascript");
        response.end("");
      });
    },
    // After Vite's own bundle hooks, which fold CSS-only chunks into their importers.
    enforce: "post",
    generateBundle: {
      order: "post",
      handler(_, bundle) {
        const modules = [...this.getModuleIds()];
        const routes = modules
          .filter((module) => /[\\/]src[\\/]routes[\\/][^\\/?]+\.tsx$/.test(module))
          .map((file): RouteSource => {
            const split = modules.includes(file + SPLIT_COMPONENT) ? file + SPLIT_COMPONENT : null;
            return {
              id: routeId(readFileSync(file, "utf8"), file),
              component: split,
              lazyImports:
                split === null ? [] : (this.getModuleInfo(split)?.dynamicallyImportedIds ?? []),
            };
          });
        const catalogs = Object.fromEntries(
          modules.flatMap((module) => {
            const locale = /[\\/]src[\\/]locales[\\/]([^\\/]+)\.json$/.exec(module)?.[1];
            return locale === undefined ? [] : [[locale, module]];
          }),
        );
        if (!(DEFAULT_LOCALE in catalogs))
          throw new Error("startup_preload_without_default_catalog");
        this.emitFile({
          type: "asset",
          fileName: STARTUP_PRELOAD_PATH.slice(1),
          source: startupPreloadScript(startupManifest(bundle, routes, catalogs, base)),
        });
      },
    },
  };
}
