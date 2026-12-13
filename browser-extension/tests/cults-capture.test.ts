/** Cults capture uses the native free-download flow without exporting account or CSRF data. */
import { beforeEach, afterEach, describe, it, expect, vi } from "vitest";
import {
  cultsProvider,
  requestCultsInMainWorld as requestPage,
  cultsDownloadUrl,
  cultsCaptureFromPage,
  downloadCultsCandidate,
} from "../cults-capture.ts";
import { createProviderPage } from "../provider-adapter.ts";
import { CULTS_ROUTES, cultsSourceUrl } from "../cults-routes.ts";
const PAGE = "https://cults3d.com/en/3d-model/tool/cube";
function requestCultsInMainWorld(args: Omit<Parameters<typeof requestPage>[1], "canonicalUrl">) {
  return requestPage(CULTS_ROUTES, { ...args, canonicalUrl: location.origin + location.pathname });
}
function publication() {
  document.body.innerHTML =
    '<main><h2><a href="/en/users/Maker">Maker</a></h2><a href="/en/licenses#cc_by">CC BY</a><form method="post" action="/en/free_orders?creation_slug=cube"><input name="authenticity_token" value="never-export"></form></main>';
}
function order(
  body = '<main><a data-turbo-target="link" href="/en/3d-model/tool/cube">Cube</a><a data-turbo="false" href="/en/downloads/100?creation=cube">Download all</a></main>',
) {
  const response = new Response(body);
  Object.defineProperty(response, "url", { value: "https://cults3d.com/en/orders/200" });
  return response;
}
beforeEach(() => {
  vi.stubGlobal("location", {
    hostname: "cults3d.com",
    origin: "https://cults3d.com",
    pathname: "/en/3d-model/tool/cube",
  });
  publication();
});
afterEach(() => {
  vi.unstubAllGlobals();
  document.body.replaceChildren();
  document.head.querySelectorAll("link[hreflang]").forEach((link) => link.remove());
});
describe("translated Cults models", () => {
  function spanishPage() {
    location.pathname = "/es/modelo-3d/herramientas/cube";
    document.head.insertAdjacentHTML(
      "beforeend",
      `<link rel="alternate" hreflang="en" href="${PAGE}">`,
    );
    document.body.innerHTML = `<main><h1>Cubo</h1><h2><a href="/es/usuarios/Ada">Ada</a></h2>
      <script type="application/ld+json">{"@type":"MediaObject","name":"Cube"}</script>
      <a rel="license" href="/es/licencias#cc_by">CC BY</a>
      <form method="post" action="/es/free_orders?creation_slug=cube"><input name="authenticity_token" value="never-export"></form></main>`;
    return createProviderPage({
      browser: {
        scripting: {
          async executeScript({ func, args }) {
            return [{ result: await func!(...(args as never[])) }];
          },
        },
        permissions: { contains: vi.fn(), request: vi.fn(), remove: vi.fn() },
      },
      tabId: 7,
      title: "Cubo",
      url: PAGE,
      signal: new AbortController().signal,
    });
  }
  const visible = { pageTitle: "Cubo", jsonLd: [], challengeDetected: false };
  it("uses only one published English link from the current Cults page", async () => {
    const page = { ...spanishPage(), url: location.origin + location.pathname };
    expect(await cultsSourceUrl(page, "cube")).toBe(PAGE);
    document.head.append(document.querySelector("link[hreflang]")!.cloneNode());
    expect(await cultsSourceUrl(page, "cube")).toBeNull();
    document.querySelector("link[hreflang]")!.remove();
    location.pathname += "-other";
    expect(await cultsSourceUrl(page, "cube")).toBeNull();
  });
  it("preserves the localized source of a Spanish Cults archive", async () => {
    const capture = await cultsProvider().discover(spanishPage(), visible);
    expect(capture.source).toMatchObject({
      canonical_url: PAGE,
      source_item_id: "cube",
      fields: {
        title: { value: "Cubo" },
        creator_name: { value: "Ada" },
        creator_url: { value: "https://cults3d.com/es/usuarios/Ada" },
        license_text: { value: "CC BY" },
        license_url: { value: "https://cults3d.com/es/licencias" },
      },
    });
    expect(capture.candidates.map((file) => file.filename)).toEqual(["cube.zip"]);
  });
  it("keeps local attribution for a manual file without touching the Cults checkout", async () => {
    const page = spanishPage();
    document.querySelector("form")!.setAttribute("action", "/es/orders?creation_slug=cube");
    vi.stubGlobal("fetch", vi.fn());
    const draft = await cultsProvider().discover(page, visible);
    expect(draft.state).toBe("manual_file_required");
    expect(draft.manual_file?.gallery).toBe("opt_in");
    expect(draft.candidates).toEqual([]);
    expect(draft.source.fields).toMatchObject({
      title: { value: "Cubo" },
      creator_name: { value: "Ada" },
      license_text: { value: "CC BY" },
    });
    expect(JSON.stringify(draft)).not.toContain("never-export");
    expect(fetch).not.toHaveBeenCalled();
  });
  it("recognizes the Spanish login after trying the free download", async () => {
    const page = spanishPage();
    const provider = cultsProvider();
    const draft = await provider.discover(page, visible);
    const response = new Response("login");
    Object.defineProperty(response, "url", {
      value: "https://cults3d.com/es/opcion-inicio-sesion",
    });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response));
    await expect(provider.resolve(page, draft, draft.candidates)).rejects.toMatchObject({
      recovery: "sign_in",
    });
    expect(fetch).toHaveBeenCalledWith(
      "https://cults3d.com/es/free_orders?creation_slug=cube",
      expect.objectContaining({ method: "POST" }),
    );
  });
  it("never posts the free order if the linked model changes during review", async () => {
    const page = spanishPage();
    const provider = cultsProvider();
    const draft = await provider.discover(page, visible);
    expect(draft.candidates).toHaveLength(1);
    document.querySelector("link[hreflang]")!.setAttribute("href", PAGE + "-other");
    vi.stubGlobal("fetch", vi.fn());
    await expect(provider.resolve(page, draft, draft.candidates)).rejects.toThrow("Open Download");
    expect(fetch).not.toHaveBeenCalled();
  });
});
describe("requestCultsInMainWorld", () => {
  it("recognizes a free archive with underscores in the published slug", async () => {
    const slug = "cable-clip-rolling_printings";
    location.pathname = `/en/3d-model/gadget/${slug}`;
    document.querySelector("form")!.setAttribute("action", `/en/free_orders?creation_slug=${slug}`);
    const result = await requestCultsInMainWorld({ publicationId: slug, operation: "metadata" });
    expect(cultsCaptureFromPage(location.origin + location.pathname, result).candidates).toEqual([
      { id: `cults:${slug}:archive`, filename: `${slug}.zip`, fileType: "other" },
    ]);
  });
  it("exposes the free publication package", async () => {
    const result = await requestCultsInMainWorld({ publicationId: "cube", operation: "metadata" });
    const capture = cultsCaptureFromPage(PAGE, result);
    expect(capture.candidates).toEqual([
      { id: "cults:cube:archive", filename: "cube.zip", fileType: "other" },
    ]);
    expect(capture.source.fields.license_text).toEqual({ value: "CC BY", origin: "confirmed" });
    expect(JSON.stringify(result)).not.toContain("never-export");
  });
  it("preserves additional published source terms", async () => {
    document.querySelector('main a[href*="licenses"]')!.outerHTML =
      '<ul><li><a href="/en/licenses#cc_by">CC BY</a></li><li><a href="/en/pages/no-ai"><svg><text>AI icon</text></svg>No AI</a></li></ul>';
    const capture = cultsCaptureFromPage(
      PAGE,
      await requestCultsInMainWorld({ publicationId: "cube", operation: "metadata" }),
    );
    expect(capture.source.fields.license_text).toEqual({
      value: "CC BY; No AI",
      origin: "confirmed",
    });
  });
  it("refuses paid checkout", async () => {
    document.querySelector("form")!.setAttribute("action", "/en/orders?creation_slug=cube");
    expect(await requestCultsInMainWorld({ publicationId: "cube", operation: "download" })).toEqual(
      { ok: false, code: "native_download_required" },
    );
  });
  it("rejects another publication", async () => {
    expect(
      await requestCultsInMainWorld({ publicationId: "other", operation: "download" }),
    ).toEqual({ ok: false, code: "contract_changed" });
  });
  it("resolves the native free download", async () => {
    vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
      expect(init.credentials).toBe("same-origin");
      if (init.method === "POST") {
        expect(url).toBe("https://cults3d.com/en/free_orders?creation_slug=cube");
        expect(String(init.body)).toBe("authenticity_token=never-export");
        return order();
      }
      expect(url).toBe("https://cults3d.com/en/downloads/100?creation=cube");
      const response = new Response("archive");
      Object.defineProperty(response, "url", {
        value: "https://download.cults3d.com/uploads/creation_zip/file/100/cube.zip",
      });
      return response;
    });
    const result = await requestCultsInMainWorld({ publicationId: "cube", operation: "download" });
    expect(result).toMatchObject({
      ok: true,
      downloadUrl: "https://download.cults3d.com/uploads/creation_zip/file/100/cube.zip",
    });
    expect(JSON.stringify(result)).not.toContain("never-export");
  });
  it("identifies the Cults sign-in page for a free model", async () => {
    const response = new Response("login");
    Object.defineProperty(response, "url", { value: "https://cults3d.com/en/log-in-choice" });
    vi.stubGlobal("fetch", async () => response);
    const result = await requestCultsInMainWorld({ publicationId: "cube", operation: "download" });
    expect(result).toEqual({ ok: false, code: "sign_in_required" });
    expect(() =>
      cultsDownloadUrl(
        { id: "cults:cube:archive", filename: "cube.zip", fileType: "other" },
        result,
      ),
    ).toThrow(
      expect.objectContaining({
        recovery: "sign_in",
        message: expect.stringMatching(/Sign in to Cults/),
      }),
    );
  });
  it("ignores sign-in lookalikes outside Cults", async () => {
    const response = new Response("unrelated");
    Object.defineProperty(response, "url", { value: "https://other.example/en/log-in-choice" });
    vi.stubGlobal("fetch", async () => response);
    expect(await requestCultsInMainWorld({ publicationId: "cube", operation: "download" })).toEqual(
      { ok: false, code: "native_download_required" },
    );
  });
  it("rejects an order for another publication", async () => {
    vi.stubGlobal("fetch", async () =>
      order(
        '<main><a data-turbo-target="link" href="/en/3d-model/tool/other">Other</a><a data-turbo="false" href="/en/downloads/100?creation=cube">Download</a></main>',
      ),
    );
    expect(await requestCultsInMainWorld({ publicationId: "cube", operation: "download" })).toEqual(
      { ok: false, code: "contract_changed" },
    );
  });
  it("rejects an order that links to the same path on another site", async () => {
    const fetchImpl = vi.fn(async () =>
      order(
        '<main><a data-turbo-target="link" href="https://other.example/en/3d-model/tool/cube">Cube</a><a data-turbo="false" href="/en/downloads/100">Download</a></main>',
      ),
    );
    vi.stubGlobal("fetch", fetchImpl);
    expect(await requestCultsInMainWorld({ publicationId: "cube", operation: "download" })).toEqual(
      { ok: false, code: "contract_changed" },
    );
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });
  it("bounds order response", async () => {
    vi.stubGlobal("fetch", async () => order("x".repeat(2 * 1024 * 1024 + 1)));
    expect(await requestCultsInMainWorld({ publicationId: "cube", operation: "download" })).toEqual(
      { ok: false, code: "contract_changed" },
    );
  });
  it("reports provider request failure", async () => {
    vi.stubGlobal("fetch", async () => {
      throw Error("offline");
    });
    expect(await requestCultsInMainWorld({ publicationId: "cube", operation: "download" })).toEqual(
      { ok: false, code: "request_failed" },
    );
  });
});
describe("downloadCultsCandidate", () => {
  it("retains original archive bytes", async () => {
    const file = await downloadCultsCandidate({
      candidate: { id: "cults:cube:archive", filename: "cube.zip", fileType: "other" },
      result: {
        ok: true,
        publicationId: "cube",
        source: {},
        jsonLd: [],
        downloadUrl: "https://download.cults3d.com/uploads/creation_zip/file/100/cube.zip",
      },
      fetchImpl: async (url) => {
        expect(url).toBe("https://download.cults3d.com/uploads/creation_zip/file/100/cube.zip");
        const response = new Response("original archive");
        Object.defineProperty(response, "url", {
          value: "https://download.cults3d.com/uploads/creation_zip/file/100/cube.zip",
        });
        return response;
      },
    });
    expect(await file.file.text()).toBe("original archive");
  });
  it.each([
    "https://evil.test/uploads/creation_zip/file/100/cube.zip",
    "https://download.cults3d.com/unrelated/cube.zip",
  ])("rejects unrelated redirect %s", async (url) => {
    await expect(
      downloadCultsCandidate({
        candidate: { id: "cults:cube:archive", filename: "cube.zip", fileType: "other" },
        result: {
          ok: true,
          publicationId: "cube",
          source: {},
          jsonLd: [],
          downloadUrl: url,
        },
        fetchImpl: async () => {
          const response = new Response("wrong");
          Object.defineProperty(response, "url", { value: url });
          return response;
        },
      }),
    ).rejects.toThrow("supported archive");
  });
});
