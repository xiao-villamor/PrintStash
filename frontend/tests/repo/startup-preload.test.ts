/** The document preloads the code and catalog of the URL it opens, as the build laid them out. */
import { runInNewContext } from "node:vm";
import { afterEach, describe, expect, it } from "vitest";
import {
  routeId,
  startupManifest,
  startupPreloadScript,
  routeMatch,
  type BuiltBundle,
  type BuiltChunk,
  type RouteSource,
} from "../../scripts/startup-preload";

function chunk(
  fileName: string,
  moduleIds: string[],
  imports: string[] = [],
  css: string[] = [],
): BuiltChunk {
  return {
    type: "chunk",
    fileName,
    isEntry: fileName === "assets/index.js",
    moduleIds,
    imports,
    viteMetadata: { importedCss: new Set(css) },
  };
}

const ROUTES = "/app/src/routes";
const split = (file: string) => `${ROUTES}/${file}?tsr-split=component`;
const bundle: BuiltBundle = Object.fromEntries(
  [
    chunk("assets/index.js", ["/app/src/main.tsx"], ["assets/shell.js"]),
    chunk("assets/shell.js", ["/app/src/root-layout.tsx"]),
    chunk("assets/app.js", [split("_app.tsx")], ["assets/shell.js"]),
    chunk(
      "assets/library.js",
      [split("_app.index.tsx")],
      ["assets/cards.js"],
      ["assets/library.css"],
    ),
    chunk("assets/cards.js", ["/app/src/components/model-card.tsx"], ["assets/shell.js"]),
    chunk("assets/models-route.js", [split("_app.models.$id.tsx")], ["assets/shell.js"]),
    chunk("assets/model-detail.js", ["/app/src/pages/model-detail.tsx"], ["assets/cards.js"]),
    chunk("assets/viewer.js", ["/app/src/components/stl-viewer.tsx"]),
    chunk("assets/missing.js", [split("_app.$.tsx")]),
    chunk("assets/share.js", [split("share.$token.tsx")]),
    chunk("assets/en.js", ["/app/src/locales/en.json"]),
    chunk("assets/es.js", ["/app/src/locales/es.json"]),
  ].map((output) => [output.fileName, output]),
);
const routes: RouteSource[] = [
  { id: "__root__", component: null, lazyImports: [] },
  { id: "/_app", component: split("_app.tsx"), lazyImports: [] },
  { id: "/_app/", component: split("_app.index.tsx"), lazyImports: [] },
  {
    id: "/_app/models/$id",
    component: split("_app.models.$id.tsx"),
    lazyImports: ["/app/src/pages/model-detail.tsx"],
  },
  { id: "/_app/$", component: split("_app.$.tsx"), lazyImports: [] },
  { id: "/share/$token", component: split("share.$token.tsx"), lazyImports: [] },
];
const catalogs = { en: "/app/src/locales/en.json", es: "/app/src/locales/es.json" };

describe("startup manifest", () => {
  const manifest = startupManifest(bundle, routes, catalogs, "/");
  const route = (path: string) =>
    manifest.routes.find((candidate) => new RegExp(candidate.pattern).test(path));

  it("preloads a route's layout, its own code and its page, but not what the document loads", () => {
    expect(route("/models/7")?.scripts.toSorted()).toEqual([
      "/assets/app.js",
      "/assets/cards.js",
      "/assets/model-detail.js",
      "/assets/models-route.js",
    ]);
  });

  it("preloads the stylesheets the route's code imports", () => {
    expect(route("/")).toMatchObject({
      scripts: expect.arrayContaining(["/assets/library.js", "/assets/cards.js"]),
      styles: ["/assets/library.css"],
    });
  });

  it("ranks a specific route over a parameter, a parameter over the catch-all", () => {
    expect(route("/")?.scripts).toContain("/assets/library.js");
    expect(route("/models/7")?.scripts).toContain("/assets/models-route.js");
    expect(route("/models/7/extra")?.scripts).toContain("/assets/missing.js");
    expect(route("/share/token")?.scripts).toEqual(["/assets/share.js"]);
  });

  it("preloads each language's catalog under the served base", () => {
    expect(startupManifest(bundle, routes, catalogs, "/vault/").catalogs).toEqual({
      en: { scripts: ["/vault/assets/en.js"], styles: [] },
      es: { scripts: ["/vault/assets/es.js"], styles: [] },
    });
  });

  it("fails the build for a route whose code is in no chunk", () => {
    const orphan = { id: "/_app/lost", component: split("_app.lost.tsx"), lazyImports: [] };

    expect(() => startupManifest(bundle, [...routes, orphan], catalogs, "/")).toThrow(
      "startup_preload_module_without_chunk",
    );
  });
});

describe("route ids", () => {
  it.each([
    ["/_app/", "^/?$"],
    ["/_app/builds", "^/builds/?$"],
    ["/_app/builds_/$id", "^/builds/[^/]+/?$"],
    ["/_app/library/similar", "^/library/similar/?$"],
    ["/_app/$", "^(?:/.*)?/?$"],
    ["/_app/setup-appearance", "^/setup-appearance/?$"],
  ])("reads %s as %s", (id, pattern) => {
    expect(routeMatch(id).pattern).toBe(pattern);
  });

  it("reads the id the router generator keeps in a route file", () => {
    const source = 'export const Route = createFileRoute("/_app/models/$id")({ component: Page });';

    expect(routeId(source, "_app.models.$id.tsx")).toBe("/_app/models/$id");
    expect(routeId("export const Route = createRootRoute({});", "__root.tsx")).toBe("__root__");
  });

  it("fails the build for a route file it cannot read", () => {
    expect(() => routeId("export const Route = route();", "broken.tsx")).toThrow(
      "startup_preload_route_without_id: broken.tsx",
    );
  });
});

describe("running startup preload", () => {
  const script = startupPreloadScript(startupManifest(bundle, routes, catalogs, "/"));

  afterEach(() => {
    for (const link of document.head.querySelectorAll("link")) link.remove();
  });

  function open(pathname: string, storage: Pick<Storage, "getItem">) {
    runInNewContext(script, { document, location: { pathname }, localStorage: storage });
    return [...document.head.querySelectorAll("link")].map((link) => ({
      rel: link.rel,
      as: link.getAttribute("as"),
      crossOrigin: link.crossOrigin,
      href: link.getAttribute("href"),
    }));
  }
  const stored = (locale: string | null) => ({ getItem: () => locale });

  it("preloads the stored language's catalog and the opened route's code as modules", () => {
    const links = open("/models/7", stored("es"));

    expect(links).toContainEqual({
      rel: "modulepreload",
      as: null,
      crossOrigin: "",
      href: "/assets/es.js",
    });
    expect(links).toContainEqual(
      expect.objectContaining({ rel: "modulepreload", href: "/assets/model-detail.js" }),
    );
    expect(links.map((link) => link.href)).not.toContain("/assets/en.js");
  });

  it("preloads stylesheets as styles, in the same CORS mode the app requests them in", () => {
    expect(open("/", stored("en"))).toContainEqual({
      rel: "preload",
      as: "style",
      crossOrigin: "",
      href: "/assets/library.css",
    });
  });

  it.each([
    ["no stored language", stored(null)],
    ["an unknown stored language", stored("tlh")],
    [
      "unreadable storage",
      {
        getItem: () => {
          throw new Error("denied");
        },
      },
    ],
  ])("starts in English with %s", (_, storage) => {
    expect(open("/share/token", storage).map((link) => link.href)).toEqual([
      "/assets/en.js",
      "/assets/share.js",
    ]);
  });
});
