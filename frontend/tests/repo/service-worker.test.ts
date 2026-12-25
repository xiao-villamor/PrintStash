// Execute the shipped worker, including its response and lifetime promises.
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import { describe, expect, it, vi } from "vitest";

import { createLocalizationAssets } from "../../scripts/localization-assets";
import { localeDefinitions } from "@/locales/catalogs";

type WorkerEvent = {
  request: Request;
  waitUntil: (promise: Promise<unknown>) => void;
  respondWith: (promise: Promise<Response>) => void;
};
function worker({
  open,
  network,
}: {
  open: () => Promise<{
    match: (key: Request | string) => Promise<Response | undefined>;
    put: (key: Request | string, response: Response) => Promise<void>;
    addAll: (paths: string[]) => Promise<void>;
  }>;
  network: (request: Request, init?: RequestInit) => Promise<Response>;
}) {
  const handlers = new Map<string, (event: WorkerEvent) => void>();
  const deletions: string[] = [];
  runInNewContext(readFileSync(`${process.cwd()}/public/sw.js`, "utf8"), {
    self: {
      location: { origin: "https://printstash.test" },
      addEventListener: (name: string, handler: (event: WorkerEvent) => void) =>
        handlers.set(name, handler),
      skipWaiting: () => {},
      clients: { claim: () => {} },
    },
    caches: {
      open,
      keys: async () => ["printstash-shell-v11", "printstash-shell-v12", "unrelated"],
      delete: async (key: string) => {
        deletions.push(key);
      },
    },
    fetch: network,
    URL,
    Response,
    Promise,
  });
  const invoke = (
    type: string,
    path = "/theme-bootstrap.js",
    headers: HeadersInit = {},
    mode?: RequestMode,
  ) => {
    const lifetimes: Promise<unknown>[] = [];
    let response: Promise<Response> | undefined;
    // Undici refuses to construct a "navigate" Request, so expose the mode the worker reads.
    const request = new Request(`https://printstash.test${path}`, { headers });
    if (mode) Object.defineProperty(request, "mode", { value: mode });
    handlers.get(type)!({
      request,
      waitUntil: (promise) => {
        lifetimes.push(promise);
      },
      respondWith: (promise) => {
        response = promise;
      },
    });
    return { response, done: () => Promise.all(lifetimes) };
  };
  return { invoke, deletions };
}
const cache = () => ({
  match: vi
    .fn<(key: Request | string) => Promise<Response | undefined>>()
    .mockResolvedValue(undefined),
  put: vi
    .fn<(key: Request | string, response: Response) => Promise<void>>()
    .mockResolvedValue(undefined),
  addAll: vi.fn<(paths: string[]) => Promise<void>>().mockResolvedValue(undefined),
});

describe("bootstrap service worker", () => {
  it.each([
    "/private-export",
    "/api/v1/auth/me",
    "/api/v1/files/1/thumbnail",
    "/images/printers/generic-fdm.png",
  ])("leaves non-shell reads to the browser: %s", async (path) => {
    const stored = cache();
    const { response, done } = worker({
      open: async () => stored,
      network: async () => new Response("private bytes"),
    }).invoke("fetch", path);

    await done();

    expect(response).toBeUndefined();
    expect(stored.put).not.toHaveBeenCalled();
  });
  it("leaves authenticated static requests to the browser", async () => {
    const stored = cache();
    const { response, done } = worker({
      open: async () => stored,
      network: async () => new Response("authorized bytes"),
    }).invoke("fetch", "/assets/private.js", { Authorization: "Bearer test-token" });

    await done();

    expect(response).toBeUndefined();
    expect(stored.put).not.toHaveBeenCalled();
  });
  it("delivers bootstrap when cache storage rejects", async () => {
    const { response, done } = worker({
      open: async () => {
        throw new Error("cache unavailable");
      },
      network: async () => new Response("network bootstrap"),
    }).invoke("fetch");

    expect(await (await response!).text()).toBe("network bootstrap");
    await done();
  });
  it.each([
    "/theme-bootstrap.js",
    "/locale-shell.js",
    "/startup-preload.js",
    "/assets/index-hashed.js",
  ])("delivers %s without waiting for Cache Storage", async (path) => {
    const open = vi
      .fn<() => Promise<ReturnType<typeof cache>>>()
      .mockReturnValue(new Promise(() => {}));
    const network = async () => new Response("network bootstrap");
    const { response } = worker({ open, network }).invoke("fetch", path);
    expect(await (await response!).text()).toBe("network bootstrap");
  });
  it.each(Object.keys(localeDefinitions))(
    "serves the %s manifest from cache offline",
    async (locale) => {
      const path = `/manifest.${locale}.webmanifest`;
      const source = createLocalizationAssets().get(path);
      expect(source).toBeDefined();
      const files = new Map<string, Response>();
      const stored = {
        ...cache(),
        match: async (key: Request | string) =>
          files.get(key instanceof Request ? key.url : key)?.clone(),
        put: async (key: Request | string, response: Response) => {
          files.set(key instanceof Request ? key.url : key, response);
        },
      };
      let online = true;
      const runtime = worker({
        open: async () => stored,
        network: async () => {
          if (!online) throw new Error("offline");
          return new Response(source);
        },
      });

      await runtime.invoke("fetch", path).done();
      online = false;
      const response = await runtime.invoke("fetch", path).response;

      expect(await response?.json()).toMatchObject({ lang: locale });
    },
  );

  it("keeps valid network bytes when a cache write fails", async () => {
    const stored = cache();
    stored.put.mockRejectedValue(new Error("quota"));
    const { response, done } = worker({
      open: async () => stored,
      network: async () => new Response("network"),
    }).invoke("fetch");
    expect(await (await response!).text()).toBe("network");
    await done();
  });
  it("uses only the named shell cache for an offline bootstrap", async () => {
    const stored = cache();
    stored.match.mockResolvedValue(new Response("offline bootstrap"));
    const open = vi.fn<() => Promise<ReturnType<typeof cache>>>().mockResolvedValue(stored);
    const { response, done } = worker({
      open,
      network: async () => {
        throw new Error("offline");
      },
    }).invoke("fetch");
    expect(await (await response!).text()).toBe("offline bootstrap");
    expect(open).toHaveBeenCalledWith("printstash-shell-v12");
    await done();
  });
  it("reuses HTTP-cached immutable assets during reload", async () => {
    const network = vi.fn<(request: Request, init?: RequestInit) => Promise<Response>>(
      async (_request: Request, init?: RequestInit) =>
        new Response(init?.cache === "force-cache" ? "HTTP cached bytes" : "revalidated bytes"),
    );
    const { response, done } = worker({ open: async () => cache(), network }).invoke(
      "fetch",
      "/assets/index-hashed.js",
    );
    expect(await (await response!).text()).toBe("HTTP cached bytes");
    await done();
  });

  it.each(["/theme-bootstrap.js", "/locale-shell.js", "/startup-preload.js"])(
    "preserves revalidation for mutable bootstrap: %s",
    async (path) => {
      const network = vi.fn<(request: Request, init?: RequestInit) => Promise<Response>>(
        async (_request: Request, init?: RequestInit) =>
          new Response(init?.cache === "force-cache" ? "stale bootstrap" : "current bootstrap"),
      );
      const { response, done } = worker({ open: async () => cache(), network }).invoke(
        "fetch",
        path,
      );
      expect(await (await response!).text()).toBe("current bootstrap");
      await done();
    },
  );

  it("does not rewrite an already cached hashed build asset", async () => {
    const stored = cache();
    stored.match.mockResolvedValue(new Response("cached asset"));
    const { response, done } = worker({
      open: async () => stored,
      network: async () => new Response("HTTP cached asset"),
    }).invoke("fetch", "/assets/index-hashed.js");
    expect(await (await response!).text()).toBe("HTTP cached asset");
    await done();
    expect(stored.put).not.toHaveBeenCalled();
  });
  it("precaches every bootstrap script on first installation", async () => {
    const stored = cache();
    await worker({ open: async () => stored, network: async () => new Response() })
      .invoke("install")
      .done();
    expect(stored.addAll).toHaveBeenCalledWith(
      expect.arrayContaining(["/theme-bootstrap.js", "/locale-shell.js", "/startup-preload.js"]),
    );
  });
  it("updates the shell without deleting unrelated caches", async () => {
    const runtime = worker({ open: async () => cache(), network: async () => new Response() });
    await runtime.invoke("activate").done();
    expect(runtime.deletions).toEqual(["printstash-shell-v11"]);
  });
  it("precaches the active brand icons on installation", async () => {
    const stored = cache();
    await worker({ open: async () => stored, network: async () => new Response() })
      .invoke("install")
      .done();
    expect(stored.addAll).toHaveBeenCalledWith(
      expect.arrayContaining(["/icon-light.svg?v=6", "/icon-dark.svg?v=6", "/icon-maskable.svg"]),
    );
  });
});

describe("navigation service worker", () => {
  const redirect = () => {
    // Fetch with redirect: "manual" yields an opaque redirect: status 0, never ok.
    const response = new Response(null, { status: 200 });
    Object.defineProperties(response, {
      type: { value: "opaqueredirect" },
      status: { value: 0 },
      ok: { value: false },
    });
    return response;
  };
  const shell = () => {
    const stored = cache();
    stored.match.mockImplementation(async (key) =>
      key === "/" ? new Response("cached app shell") : undefined,
    );
    return stored;
  };

  it("hands a server redirect to the browser", async () => {
    const sent = redirect();
    const { response, done } = worker({
      open: async () => shell(),
      network: async () => sent,
    }).invoke("fetch", "/login?next=%2Fsettings", {}, "navigate");

    expect(await response).toBe(sent);
    await done();
  });
  it.each([403, 404, 500])("shows a server-rendered %i page as sent", async (status) => {
    const { response, done } = worker({
      open: async () => shell(),
      network: async () => new Response("server error page", { status }),
    }).invoke("fetch", "/settings", {}, "navigate");

    const shown = await response!;
    expect(shown.status).toBe(status);
    expect(await shown.text()).toBe("server error page");
    await done();
  });
  it("serves the cached shell when the network fails", async () => {
    const { response, done } = worker({
      open: async () => shell(),
      network: async () => {
        throw new TypeError("offline");
      },
    }).invoke("fetch", "/settings", {}, "navigate");

    expect(await (await response!).text()).toBe("cached app shell");
    await done();
  });
  it("serves the offline page when no shell is cached", async () => {
    const stored = cache();
    stored.match.mockImplementation(async (key) =>
      key === "/offline.html" ? new Response("offline page") : undefined,
    );
    const { response, done } = worker({
      open: async () => stored,
      network: async () => {
        throw new TypeError("offline");
      },
    }).invoke("fetch", "/settings", {}, "navigate");

    expect(await (await response!).text()).toBe("offline page");
    await done();
  });
  it.each([
    "/authorize?response_type=code&client_id=https%3A%2F%2Fclient.test",
    "/mcp/consent/abc_DEF-123",
    "/mcp",
    "/register",
    "/token",
    "/revoke",
    "/.well-known/oauth-authorization-server",
    "/.well-known/oauth-protected-resource/mcp",
  ])("leaves the server-rendered OAuth surface to the browser: %s", async (path) => {
    const stored = shell();
    const { response, done } = worker({
      open: async () => stored,
      network: async () => new Response("consent page"),
    }).invoke("fetch", path, {}, "navigate");

    await done();

    expect(response).toBeUndefined();
    expect(stored.put).not.toHaveBeenCalled();
  });
});

describe("server document routing", () => {
  // nginx.conf and vite.config.ts send these paths to the API. The worker must
  // leave exactly the same set alone, or a server page becomes the app shell.
  const nginxServerDocument = () => {
    const location = readFileSync(`${process.cwd()}/nginx.conf`, "utf8")
      .split("\n")
      .find((line) => line.includes("location ~") && line.includes("/authorize"));
    const pattern = /location ~ (\S+) \{/.exec(location ?? "")?.[1];
    if (!pattern) throw new Error("nginx.conf has no OAuth location");
    return new RegExp(pattern);
  };
  const viteServerDocument = () => {
    const source = readFileSync(`${process.cwd()}/vite.config.ts`, "utf8");
    const keys = [...source.matchAll(/^\s+"(\^[^"]+)": \{/gm)].map((match) =>
      JSON.parse(`"${match[1]}"`),
    );
    expect(keys).toHaveLength(2);
    return (path: string) => keys.some((key) => new RegExp(key).test(path));
  };
  const workerLeavesAlone = (path: string) =>
    worker({ open: async () => cache(), network: async () => new Response("page") }).invoke(
      "fetch",
      path,
      {},
      "navigate",
    ).response === undefined;

  it.each([
    "/mcp",
    "/mcp/",
    "/mcpx",
    "/mcp/consent/abc_DEF-123",
    "/mcp/consent/",
    "/mcp/consent/a/b",
    "/authorize",
    "/authorize/extra",
    "/authorized",
    "/register",
    "/token",
    "/tokens",
    "/revoke",
    "/.well-known/oauth-authorization-server",
    "/.well-known/oauth-protected-resource/mcp",
    "/.well-known/oauth-protected-resource",
    "/.well-known/openid-configuration",
    "/login",
    "/settings",
  ])("agrees with nginx about %s", (path) => {
    expect(workerLeavesAlone(path)).toBe(nginxServerDocument().test(path));
  });
  it.each(["/mcp", "/mcp/consent/abc", "/authorize", "/token", "/login", "/mcp/"])(
    "agrees with the Vite proxy about %s",
    (path) => {
      expect(workerLeavesAlone(path)).toBe(viteServerDocument()(path));
    },
  );
});
