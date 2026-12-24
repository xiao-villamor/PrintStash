/** Defends the popup's user-visible states through real DOM events and browser boundary fakes. */
import { UploadRequest } from "./support/upload-request.ts";
import { readFile } from "node:fs/promises";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fakeBrowser } from "@webext-core/fake-browser";
import { ALL_MARKETPLACE_ACCESS_ORIGINS, marketplaceAccessOrigins } from "../marketplace-access.ts";
import { MARKETPLACE_ORIGINS } from "../source-providers.ts";

const popupHtml = await readFile("entrypoints/popup/index.html", "utf8");
const extensionVersion = JSON.parse(await readFile("package.json", "utf8")).version;

const pairedVault = "https://prints.example.com";

function response(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function requiredElement<T extends Element>(selector: string, constructor: { new (): T }): T {
  const element = document.querySelector(selector);
  if (!(element instanceof constructor)) throw new Error(`Missing ${selector}`);
  return element;
}

const button = (selector: string) => requiredElement(selector, HTMLButtonElement);
const element = (selector: string) => requiredElement(selector, HTMLElement);

function stringBody(options: RequestInit): string {
  if (typeof options.body !== "string") throw new TypeError("Expected a string request body");
  return options.body;
}

function deferred<T>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  const promise = new Promise<T>((settle) => {
    resolve = settle;
  });
  return { promise, resolve };
}

async function settle() {
  await new Promise((resolve) => setTimeout(resolve, 0));
  await new Promise((resolve) => setTimeout(resolve, 0));
}

function changeVisibility(hidden: boolean) {
  vi.spyOn(document, "hidden", "get").mockReturnValue(hidden);
  document.dispatchEvent(new Event("visibilitychange"));
}

/**
 * A Printables tab: it answers the visible-page read, and runs the link
 * mutation in its own world, through the stubbed fetch, as Chrome would.
 */
function printablesTab(
  page: { pageTitle: string; jsonLd: string[] } = {
    pageTitle: "3DBenchy",
    jsonLd: [],
  },
) {
  return vi.fn(async (details: { func?: (...args: never[]) => unknown; args?: unknown[] }) => {
    const first = details.args?.[0];
    if (first && typeof first === "object" && "groups" in first) {
      const run = details.func as (...args: unknown[]) => unknown;
      return [{ frameId: 0, result: await run(...(details.args ?? [])) }];
    }
    if (first && typeof first === "object" && "maxScripts" in first)
      return [{ frameId: 0, result: page }];
    return [{ frameId: 0, result: null }];
  });
}

function releaseDocumentListeners(): AbortController {
  const closed = new AbortController();
  const listen = document.addEventListener.bind(document);
  vi.spyOn(document, "addEventListener").mockImplementation(
    (type: string, listener: EventListenerOrEventListenerObject, options) =>
      listen(type, listener, {
        ...(typeof options === "object" ? options : { capture: options }),
        signal: closed.signal,
      }),
  );
  return closed;
}

let pagePicture: { picture?: string; describes?: string } | null = null;

function answerPagePicture() {
  let provider: typeof fakeBrowser.scripting.executeScript = vi.fn();
  Object.defineProperty(fakeBrowser.scripting, "executeScript", {
    configurable: true,
    get: () =>
      new Proxy(provider, {
        apply: (target, self, args: Parameters<typeof provider>) => {
          const [call] = args as unknown as [{ func?: unknown; args?: unknown }];
          return !call.args && String(call.func).includes("og:image")
            ? Promise.resolve([{ frameId: 0, documentId: "page", result: pagePicture }])
            : Reflect.apply(target, self, args);
        },
      }),
    set: (next: typeof provider) => (provider = next),
  });
}

describe("popup browser adapters", () => {
  let popupClosed: AbortController;
  afterEach(() => {
    popupClosed.abort();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  beforeEach(() => {
    vi.resetModules();
    popupClosed = releaseDocumentListeners();
    pagePicture = null;
    answerPagePicture();
    UploadRequest.instances = [];
    vi.stubGlobal(
      "URL",
      class extends URL {
        static createObjectURL = vi.fn(() => "blob:test-cover");
        static revokeObjectURL = vi.fn();
      },
    );
    vi.stubGlobal("XMLHttpRequest", UploadRequest);
    fakeBrowser.reset();
    document.documentElement.innerHTML = popupHtml;
    vi.stubGlobal("chrome", fakeBrowser);
    vi.stubGlobal("browser", fakeBrowser);
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "3DBenchy",
        url: "https://www.printables.com/model/3161-3d-benchy/files",
      },
    ]);
    fakeBrowser.permissions.contains = vi.fn().mockResolvedValue(true);
    fakeBrowser.permissions.request = vi.fn().mockResolvedValue(true);
    fakeBrowser.permissions.remove = vi.fn().mockResolvedValue(true);
    fakeBrowser.scripting.executeScript = vi.fn();
    fakeBrowser.tabs.create = vi.fn();
    fakeBrowser.runtime.getManifest = vi.fn().mockReturnValue({ version: extensionVersion });
  });

  it("shows literal collection suggestions without persisting private labels", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://vault.test",
      deviceCredential: "device-secret",
    });
    const requests: string[] = [];
    vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
      const url = String(input);
      requests.push(url);
      if (url.includes("/capture-destinations?"))
        return response([{ id: 7, label: "Parts / <img src=x>" }]);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      return response({});
    });
    await import("../popup.ts");
    await settle();
    const collection = requiredElement("#capture-collection", HTMLInputElement);
    const list = element("#collection-options");
    list.scrollIntoView = vi.fn();
    collection.value = "Parts";
    collection.dispatchEvent(new Event("input"));
    await vi.waitFor(() => expect(element("#collection-options").children).toHaveLength(2));
    expect(requests).toContain("https://vault.test/api/v1/inbox/capture-destinations?q=Parts");
    expect(list.scrollIntoView).toHaveBeenCalledWith({ block: "nearest" });
    expect([...list.children].map((option) => option.textContent)).toEqual([
      "Choose in Pending Imports",
      "Parts / <img src=x>",
    ]);
    expect(list.querySelector("img")).toBeNull();
    expect(JSON.stringify(await fakeBrowser.storage.local.get(null))).not.toContain("Parts");
  });

  it.each([
    ["no matches", 200, "No matching collections."],
    ["server error", 503, "Collection suggestions are unavailable."],
  ] as const)("reveals collection feedback for %s", async (_, status, message) => {
    await fakeBrowser.storage.local.set(pairedDevice);
    vi.stubGlobal("fetch", async (input: RequestInfo | URL) =>
      String(input).endsWith("/health") ? readyVault() : response([], status),
    );
    await import("../popup.ts");
    await settle();
    const feedback = element("#collection-feedback");
    feedback.scrollIntoView = vi.fn();
    const collection = requiredElement("#capture-collection", HTMLInputElement);
    collection.value = "Unknown";
    collection.dispatchEvent(new Event("input"));
    await vi.waitFor(() => expect(feedback.hidden).toBe(false));
    expect(feedback.textContent).toContain(message);
    expect(feedback.scrollIntoView).toHaveBeenCalledWith({ block: "nearest" });
  });

  async function reviewLargeModel(fileTotal = 65) {
    await fakeBrowser.storage.local.set({ vault: pairedVault, deviceCredential: "device-secret" });
    const metadata = {
      data: {
        print: {
          id: "3161",
          name: "Miniature people",
          user: { publicUsername: "Scale Studio" },
          stls: Array.from({ length: fileTotal }, (_, index) => ({
            id: String(index + 1),
            name: `${index}.stl`,
            fileSize: 4,
          })),
          downloadPacks: [{ id: "801", fileType: "MODEL_FILES", fileSize: 94_029_306 }],
        },
      },
    };
    vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "https://api.printables.com/graphql/") return response(metadata);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      return response({}, 404);
    });
    fakeBrowser.scripting.executeScript = printablesTab();
    await import("../popup.ts");
    await settle();

    button("#capture").click();
    await vi.waitFor(() =>
      expect(document.querySelectorAll("#candidate-list input")).toHaveLength(
        Math.min(100, fileTotal + 1),
      ),
    );
  }

  function searchFiles(query: string) {
    const field = requiredElement("#file-search", HTMLInputElement);
    field.value = query;
    field.dispatchEvent(new Event("input"));
    return field;
  }

  it("bounds a long review to one page of controls", async () => {
    await reviewLargeModel(4588);
    expect(element("#files-range").textContent).toBe("1–100 of 4589");
    expect(button("#files-previous").disabled).toBe(true);
    expect(button("#files-next").disabled).toBe(false);
    expect(element("#file-count").textContent).toBe("0 of 4589");
    expect(element("#selection-message").textContent).toContain("500");
  });

  it("keeps checked files when paging", async () => {
    await reviewLargeModel(203);
    button("#files-next").click();
    requiredElement("#candidate-list input", HTMLInputElement).click();
    button("#files-next").click();
    expect(button("#files-next").disabled).toBe(true);
    expect(element("#files-range").textContent).toBe("201–204 of 204");
    button("#files-previous").click();
    expect(requiredElement("#candidate-list input", HTMLInputElement).checked).toBe(true);
    expect(element("#file-count").textContent).toBe("2 of 204");
  });

  it("finds an off-page file without including the ZIP", async () => {
    await reviewLargeModel(4588);
    button("#files-next").click();
    searchFiles("4587.stl");
    expect(element("#file-paging").hidden).toBe(true);
    button("#files-toggle").click();
    expect(element("#candidate-list label:has(:checked)").textContent).toContain("4587.stl");
    expect(element("#file-count").textContent).toBe("1 of 4589");
    expect(element("#selection-message").hidden).toBe(true);
    searchFiles("");
    expect(element("#files-range").textContent).toBe("1–100 of 4589");
    expect(requiredElement("#candidate-list input", HTMLInputElement).checked).toBe(false);
  });

  it("applies bulk actions across every matching page", async () => {
    await reviewLargeModel(1286);
    searchFiles(".stl");
    button("#files-toggle").click();
    expect(element("#file-count").textContent).toBe("1286 of 1287");
    expect(button("#capture").disabled).toBe(true);
    button("#files-next").click();
    expect(requiredElement("#candidate-list input", HTMLInputElement).checked).toBe(true);
    button("#files-toggle").click();
    expect(element("#file-count").textContent).toBe("0 of 1287");
  });

  it("explains a large ZIP when explicitly selected", async () => {
    await reviewLargeModel(1286);
    requiredElement("#candidate-list input", HTMLInputElement).click();
    button("#page-done").click();
    expect(element("#selection-message").hidden).toBe(false);
    expect(element("#selection-message").textContent).toContain("500");
    expect(element("#file-count").textContent).toBe("1 of 1287");
  });

  it("identifies the designer in review", async () => {
    await reviewLargeModel();
    button("#page-done").click();
    expect(element("#source").textContent).toBe("Scale Studio · Printables");
  });

  it("filters filenames without changing the selection", async () => {
    await reviewLargeModel();
    searchFiles("  63.STL ");
    expect(element("#candidate-list label:not([hidden])").textContent).toContain("63.stl");
    expect(document.querySelectorAll("#candidate-list label:not([hidden])")).toHaveLength(1);
    expect(element("#file-count").textContent).toBe("1 of 66");
  });

  it("shows matches from the first row after scrolling", async () => {
    await reviewLargeModel();
    const viewport = element("#capture-content");
    viewport.scrollTop = 320;
    searchFiles("stl");
    expect(viewport.scrollTop).toBe(0);
  });

  it("limits bulk changes to matches", async () => {
    await reviewLargeModel();
    searchFiles("63.stl");
    expect(button("#files-toggle").textContent).toBe("Select matches");
    button("#files-toggle").click();
    expect(element("#file-count").textContent).toBe("2 of 66");
    button("#files-toggle").click();
    searchFiles("");
    expect(element("#candidate-list label:has(:checked)").textContent).toContain("Model files.zip");
    expect(element("#file-count").textContent).toBe("1 of 66");
  });

  it("reports selections outside the search", async () => {
    await reviewLargeModel();
    searchFiles("63.stl");
    expect(element("#hidden-count").textContent).toBe("1 selected outside this search");
    button("#show-all-files").click();
    expect(element("#hidden-selection").hidden).toBe(true);
    expect(document.querySelectorAll("#candidate-list label:not([hidden])")).toHaveLength(66);
    expect(document.activeElement).toBe(element("#file-search"));
  });

  it("explains no matches", async () => {
    await reviewLargeModel();
    searchFiles("unknown.obj");
    expect(element("#no-matches").hidden).toBe(false);
    expect(button("#files-toggle").disabled).toBe(true);
    expect(button("#capture").disabled).toBe(false);
  });

  it("clears file search on Escape", async () => {
    await reviewLargeModel();
    const field = searchFiles("63.stl");
    field.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    expect(field.value).toBe("");
    expect(document.querySelectorAll("#candidate-list label:not([hidden])")).toHaveLength(66);
    expect(element("#candidate-panel").hidden).toBe(false);
  });

  it("clears the limit warning after deselecting all", async () => {
    await reviewLargeModel();
    button("#files-toggle").click();
    button("#files-toggle").click();
    expect(element("#selection-message").hidden).toBe(true);
  });

  it("bounds the selection on a ZIP-backed publication", async () => {
    await reviewLargeModel();
    expect(element("#files-title").textContent).toBe("1 of 66 files");
    expect(element("#candidate-list").textContent).toContain("Model files.zip89.7 MB");
    expect(button("#capture").disabled).toBe(false);

    button("#files-toggle").click();

    expect(button("#capture").disabled).toBe(true);
    expect(element("#selection-message").textContent).toBe("Choose up to 64 files.");
  });

  /** A server that accepts the connection and then says nothing. */
  const silentServer = (_input: RequestInfo | URL, init: RequestInit = {}) =>
    new Promise<Response>((_resolve, reject) => {
      init.signal?.addEventListener("abort", () => reject(init.signal?.reason));
    });

  it.each([
    { label: "never answers", server: silentServer, says: "didn’t answer" },
    {
      label: "answers with a proxy error",
      server: async () => new Response("<h1>502 Bad Gateway</h1>", { status: 502 }),
      says: "error 502",
    },
    {
      label: "refuses the connection",
      server: async () => {
        throw new TypeError("Failed to fetch");
      },
      says: "Couldn't reach",
    },
  ])("stops checking when the saved server $label", async ({ server, says }) => {
    vi.stubGlobal("__PRINTSTASH_CAPTURE_TIMEOUT_MS__", 20);
    await fakeBrowser.storage.local.set({ vault: pairedVault, deviceCredential: "device-secret" });
    vi.stubGlobal("fetch", server);

    await import("../popup.ts");

    await vi.waitFor(() => expect(element("#offline").hidden).toBe(false));
    expect(element("#offline-detail").textContent).toContain("prints.example.com");
    expect(element("#offline-detail").textContent).toContain(says);
    expect(element("#capture-loading").hidden).toBe(true);
    expect(element("#capture-setup").hidden).toBe(true);
    expect(element("#connection-title").textContent).toBe("Connection problem");
    button("#tab-history").click();
    await settle();
    expect(element("#history-message").textContent).toContain("once PrintStash answers");
  });

  it("connects when the user tries again and the server is back", async () => {
    await fakeBrowser.storage.local.set({ vault: pairedVault, deviceCredential: "device-secret" });
    let down = true;
    vi.stubGlobal("fetch", async () => {
      if (down) throw new TypeError("Failed to fetch");
      return response({ status: "ok", name: "PrintStash" });
    });
    await import("../popup.ts");
    await vi.waitFor(() => expect(element("#offline").hidden).toBe(false));

    down = false;
    button("#retry-connection").click();

    await vi.waitFor(() => expect(element("#connection-title").textContent).toBe("Connected"));
    expect(element("#offline").hidden).toBe(true);
  });

  it("offers the saved connection form when the server moved", async () => {
    await fakeBrowser.storage.local.set({ vault: pairedVault, deviceCredential: "device-secret" });
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("Failed to fetch");
    });
    await import("../popup.ts");
    await vi.waitFor(() => expect(element("#offline").hidden).toBe(false));

    button("#offline-change").click();

    expect(element("#offline").hidden).toBe(true);
    expect(element("#capture-setup").hidden).toBe(false);
    expect(requiredElement("#vault", HTMLInputElement).value).toBe(pairedVault);
  });

  it("ignores suggestions returned after disconnecting", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://vault.test",
      deviceCredential: "device-secret",
    });
    const pending = deferred<Response>();
    const lookup = deferred<void>();
    vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
      if (String(input).includes("/capture-destinations?")) {
        lookup.resolve();
        return pending.promise;
      }
      if (String(input).endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      return response({});
    });
    await import("../popup.ts");
    await settle();
    requiredElement("#capture-collection", HTMLInputElement).focus();
    await lookup.promise;
    button("#edit-connection").click();
    button("#disconnect").click();
    await settle();
    pending.resolve(response([{ id: 7, label: "Old account" }]));
    await settle();
    expect(element("#collection-options").children).toHaveLength(0);
    expect(element("#connection-title").textContent).toBe("Not connected");
  });

  it("submits the keyboard-selected collection ID from the debounced combobox", async () => {
    const pageUrl = "https://models.example.com/bracket.stl";
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([{ url: pageUrl }]);
    await fakeBrowser.storage.local.set(pairedDevice);
    const searches: string[] = [];
    const writes: unknown[] = [];
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input));
      if (url.pathname.endsWith("/health")) return readyVault();
      if (url.pathname.endsWith("/capture-destinations")) {
        searches.push(url.searchParams.get("q") ?? "");
        return response([{ id: 7, label: "Parts / Brackets" }]);
      }
      if (init) writes.push(JSON.parse(stringBody(init)));
      return response({ id: 42 });
    });
    await import("../popup.ts");
    await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
    const input = requiredElement("#capture-collection", HTMLInputElement);
    expect(input.placeholder).toBe("Choose in Pending Imports");
    input.focus();
    for (const query of ["P", "Pa", "Parts"]) {
      input.value = query;
      input.dispatchEvent(new Event("input"));
    }
    await vi.waitFor(() => expect(element("#collection-options").children).toHaveLength(2));
    expect(searches).toEqual(["Parts"]);
    for (const key of ["ArrowDown", "ArrowDown", "Enter"]) {
      input.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true }));
    }
    expect(input.value).toBe("Parts / Brackets");
    expect(input.getAttribute("aria-expanded")).toBe("false");
    button("#capture").click();
    await vi.waitFor(() => expect(writes).toEqual([expect.objectContaining({ collection_id: 7 })]));
  });

  it("keeps settings available when the source tab closes before startup", async () => {
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([]);
    await fakeBrowser.storage.local.set(pairedDevice);
    vi.stubGlobal("fetch", async () => readyVault());
    await import("../popup.ts");
    await vi.waitFor(() => expect(element("#unsupported-page").hidden).toBe(false));
    expect(button("#capture").hidden).toBe(true);
    expect(fakeBrowser.scripting.executeScript).not.toHaveBeenCalled();
    button("#tab-settings").click();
    expect(element("#tab-settings").getAttribute("aria-selected")).toBe("true");
  });

  it("shows only a compact empty state for an unsupported page", async () => {
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([{ url: "https://example.com" }]);
    await fakeBrowser.storage.local.set(pairedDevice);
    vi.stubGlobal("fetch", async () => readyVault());

    await import("../popup.ts");
    await vi.waitFor(() => expect(element("#import-panel").hidden).toBe(false));

    expect(element("#unsupported-page").hidden).toBe(false);
    expect(element("#unsupported-page").textContent).toContain("Thingiverse or Printables");
    expect(element("#page-context").hidden).toBe(true);
    expect(element("#capture-preferences").hidden).toBe(true);
    expect(button("#capture").hidden).toBe(true);
  });

  it("puts the panel action beside the marketplace source badge", async () => {
    await fakeBrowser.storage.local.set(pairedDevice);
    const sendMessage = vi.spyOn(fakeBrowser.runtime, "sendMessage").mockResolvedValue(true);
    vi.stubGlobal("fetch", async () => readyVault());

    await import("../popup.ts");
    await vi.waitFor(() => expect(element("#source-actions button").hidden).toBe(false));

    expect(element("#source").parentElement).toBe(element("#source-actions"));
    expect(element("#source-actions button").textContent).toBe("Enable panel on this site");
    expect(document.querySelector("details, summary")).toBeNull();

    button("#source-actions button").click();
    await vi.waitFor(() => expect(button("#source-actions button").hidden).toBe(true));
    expect(sendMessage).toHaveBeenCalledWith({
      type: "printstash-enable-panel",
      origin: "https://www.printables.com/*",
    });
    expect(fakeBrowser.permissions.request).not.toHaveBeenCalled();
  });

  it("arms only the requested site before the toolbar closes for permission", async () => {
    await fakeBrowser.storage.local.set(pairedDevice);
    vi.stubGlobal("fetch", async () => readyVault());
    const sendMessage = vi.spyOn(fakeBrowser.runtime, "sendMessage").mockResolvedValue(false);
    await import("../popup.ts");
    await vi.waitFor(() => expect(button("#source-actions button").hidden).toBe(false));
    const permission = deferred<boolean>();
    fakeBrowser.permissions.contains = vi.fn().mockResolvedValue(false);
    fakeBrowser.permissions.request = vi.fn().mockReturnValue(permission.promise);
    button("#source-actions button").click();
    await vi.waitFor(() =>
      expect(fakeBrowser.permissions.request).toHaveBeenCalledWith({
        origins: ["https://www.printables.com/*"],
      }),
    );

    // The popup can disappear here before a sleeping worker reads any message.
    const pending = async () =>
      Object.keys(await fakeBrowser.storage.session.get(null)).filter((key) =>
        key.startsWith("panel-permission:"),
      );
    expect(await pending()).toEqual(["panel-permission:printstash-www.printables.com"]);
    expect(sendMessage).not.toHaveBeenCalled();

    // When the popup survives a refusal, a later download grant must not enable the panel.
    permission.resolve(false);
    await vi.waitFor(async () => expect(await pending()).toEqual([]));
    expect(button("#source-actions button").hidden).toBe(false);
    expect(sendMessage).not.toHaveBeenCalled();
  });

  it("defaults the browser name from Chrome and the platform", async () => {
    vi.spyOn(navigator, "userAgent", "get").mockReturnValue(
      "Mozilla/5.0 (X11; Linux x86_64) Chrome/154.0",
    );
    await import("../popup.ts");

    expect(requiredElement("#device-name", HTMLInputElement).value).toBe("Chrome on Linux");
  });

  it("focuses the inline browser-name conflict while remaining disconnected", async () => {
    vi.stubGlobal("fetch", async (url: string) =>
      url.endsWith("/claim")
        ? response({ detail: "browser_device_name_in_use" }, 409)
        : readyVault(),
    );
    await import("../popup.ts");
    await vi.waitFor(() => expect(element("#connection-title").textContent).toBe("Not connected"));
    requiredElement("#vault", HTMLInputElement).value = pairedDevice.vault;
    requiredElement("#pairing-code", HTMLInputElement).value = "test-code";
    const name = requiredElement("#device-name", HTMLInputElement);

    button("#connect").click();
    await vi.waitFor(() => expect(element("#device-name-error").hidden).toBe(false));

    expect(element("#device-name-error").textContent).toContain("name is already paired");
    expect(name.getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(name);
    expect(element("#connection-title").textContent).toBe("Not connected");
    expect(await fakeBrowser.storage.local.get()).toEqual({});
    name.dispatchEvent(new Event("input"));
    expect(element("#device-name-error").hidden).toBe(true);
  });

  it("moves the selected popup tab with arrow keys", async () => {
    await import("../popup.ts");
    await settle();
    const capture = button("#tab-capture");
    const history = button("#tab-history");

    capture.focus();
    capture.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }));

    expect(history.getAttribute("aria-selected")).toBe("true");
    expect(document.activeElement).toBe(history);
    expect(element("#view-history").hidden).toBe(false);
    expect(element("#view-capture").hidden).toBe(true);
    expect(capture.tabIndex).toBe(-1);
  });

  it("persists an explicitly selected popup tab", async () => {
    await import("../popup.ts");
    await settle();

    button("#tab-settings").click();

    await vi.waitFor(async () =>
      expect(await fakeBrowser.storage.local.get("popupTab")).toEqual({ popupTab: "settings" }),
    );
  });

  it("restores the last selected tab on an unsupported page", async () => {
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([{ url: "https://example.com/" }]);
    await fakeBrowser.storage.local.set({ popupTab: "settings" });

    await import("../popup.ts");

    await vi.waitFor(() =>
      expect(button("#tab-settings").getAttribute("aria-selected")).toBe("true"),
    );
  });

  it("opens Capture first on a supported page", async () => {
    await fakeBrowser.storage.local.set({ ...pairedDevice, popupTab: "settings" });
    vi.stubGlobal("fetch", async () => readyVault());

    await import("../popup.ts");
    await vi.waitFor(() => expect(element("#connection-title").textContent).toBe("Connected"));

    expect(button("#tab-capture").getAttribute("aria-selected")).toBe("true");
    expect(await fakeBrowser.storage.local.get("popupTab")).toEqual({ popupTab: "settings" });
  });

  it("opens the listed capture from toolbar History", async () => {
    await fakeBrowser.storage.local.set(pairedDevice);
    vi.stubGlobal("fetch", async (url: string) =>
      url.endsWith("/health")
        ? readyVault()
        : response([{ id: 47, state: "review", completion: null }]),
    );

    await import("../popup.ts");
    await vi.waitFor(() => expect(element("#connection-title").textContent).toBe("Connected"));
    button("#tab-history").click();
    await vi.waitFor(() => expect(element("#history-list").hidden).toBe(false));

    expect(element("#history-list").textContent).toContain("Needs review");
    expect(element("#history-list").textContent).not.toContain("#47");
    button("#history-list button").click();
    expect(fakeBrowser.tabs.create).toHaveBeenCalledWith({
      url: "https://prints.example.com/inbox/47",
    });
  });

  it("explains when the current model has no capture history", async () => {
    await fakeBrowser.storage.local.set(pairedDevice);
    vi.stubGlobal("fetch", async (url: string) =>
      url.endsWith("/health") ? readyVault() : response([]),
    );
    await import("../popup.ts");
    await vi.waitFor(() => expect(element("#connection-title").textContent).toBe("Connected"));

    button("#tab-history").click();

    await vi.waitFor(() =>
      expect(element("#history-message").textContent).toBe(
        "Nothing captured yet. Captures you send from this browser appear here.",
      ),
    );
    expect(element("#history-list").hidden).toBe(true);
  });

  describe("recent captures from this browser", () => {
    const recent = [{ vault: pairedVault, itemId: 47, title: "Calibration cube" }];

    /** Open History on a page that is no model, with one capture remembered. */
    async function openHistory(status: () => Response) {
      await fakeBrowser.storage.local.set({
        vault: pairedVault,
        deviceCredential: "test-device",
        recentCaptures: recent,
      });
      fakeBrowser.tabs.query = vi
        .fn()
        .mockResolvedValue([{ id: 42, title: "Pull requests", url: "https://github.com/pulls" }]);
      vi.stubGlobal("fetch", async (url: string) => {
        if (url.endsWith("/health")) return readyVault();
        if (url.endsWith("/inbox/47/capture-status")) return status();
        return response({});
      });
      await import("../popup.ts");
      await vi.waitFor(() => expect(element("#connection-title").textContent).toBe("Connected"));
      button("#tab-history").click();
    }

    it("lists them on any page", async () => {
      await openHistory(() => response({ state: "completed", completion: "complete" }));

      await vi.waitFor(() =>
        expect(element("#history-list").textContent).toContain("Calibration cubeImported"),
      );
    });

    it("keeps the rows on screen while it reads them again", async () => {
      await openHistory(() => response({ state: "completed", completion: "complete" }));
      await vi.waitFor(() => expect(element("#history-list").hidden).toBe(false));
      button("#tab-capture").click();

      button("#tab-history").click();

      expect(element("#history-list").hidden).toBe(false);
      expect(element("#history-message").hidden).toBe(true);
    });

    it("refreshes visible History after a review in PrintStash", async () => {
      let completed = false;
      await openHistory(() =>
        response(
          completed
            ? { state: "completed", completion: "complete", resulting_model_id: 37 }
            : { state: "review", completion: null },
        ),
      );
      await vi.waitFor(() =>
        expect(element("#history-list").textContent).toContain("Needs review"),
      );
      changeVisibility(true);
      completed = true;
      changeVisibility(false);
      await vi.waitFor(() => expect(element("#history-list").textContent).toContain("Imported"));
      button("#history-list button").click();
      expect(fakeBrowser.tabs.create).toHaveBeenCalledWith({ url: pairedVault + "/models/37" });
    });

    it("opens the whole partial import from recent history", async () => {
      await openHistory(() =>
        response({ state: "completed", completion: "partial", resulting_model_id: 37 }),
      );
      await vi.waitFor(() => expect(element("#history-list").hidden).toBe(false));
      button("#history-list button").click();
      expect(fakeBrowser.tabs.create).toHaveBeenCalledWith({ url: pairedVault + "/inbox/47" });
    });

    it("follows one that PrintStash is still importing", async () => {
      vi.stubGlobal("__PRINTSTASH_CAPTURE_TIMEOUT_MS__", 25);
      let reads = 0;
      await openHistory(() =>
        response(
          reads++ === 0
            ? { state: "importing", completion: null }
            : { state: "completed", completion: "complete" },
        ),
      );

      await vi.waitFor(() =>
        expect(element("#history-list").textContent).toContain("Calibration cubeImported"),
      );
    });

    it("omits one PrintStash no longer has", async () => {
      await openHistory(() => response({ detail: "pending_import_not_found" }, 404));

      await vi.waitFor(() =>
        expect(element("#history-message").textContent).toContain("Nothing captured yet."),
      );
      expect(element("#history-list").hidden).toBe(true);
    });

    it("forgets them on disconnect", async () => {
      await openHistory(() => response({ state: "completed", completion: "complete" }));

      button("#edit-connection").click();
      button("#disconnect").click();

      await vi.waitFor(async () =>
        expect(await fakeBrowser.storage.local.get("recentCaptures")).toEqual({}),
      );
    });
  });

  it("holds the view's shape while the connection is checked", async () => {
    await fakeBrowser.storage.local.set(pairedDevice);
    const health = deferred<Response>();
    vi.stubGlobal("fetch", async (input: RequestInfo | URL) =>
      String(input).endsWith("/health") ? health.promise : response({}),
    );
    await import("../popup.ts");
    await settle();
    expect(element("#capture-loading").hidden).toBe(false);

    health.resolve(response({ status: "ok", name: "PrintStash" }));

    await vi.waitFor(() => expect(element("#capture-loading").hidden).toBe(true));
  });

  it("applies the theme chosen in Settings", async () => {
    await import("../popup.ts");
    await settle();

    requiredElement('[name="theme"][value="dark"]', HTMLInputElement).click();

    await vi.waitFor(() => expect(document.documentElement.dataset.theme).toBe("dark"));
  });

  describe("in the page panel", () => {
    async function openPanel() {
      history.replaceState(null, "", "/popup.html?panel=1");
      fakeBrowser.runtime.sendMessage = vi.fn().mockResolvedValue({
        id: 42,
        title: "3DBenchy",
        url: "https://www.printables.com/model/3161-3d-benchy",
      });
      await import("../popup.ts");
      await settle();
    }
    afterEach(() => history.replaceState(null, "", "/popup.html"));

    it.each([
      ["from the toolbar", false],
      ["again", true],
    ] as const)("retires the panel when paired %s", async (_, alreadyPaired) => {
      if (alreadyPaired) await fakeBrowser.storage.local.set(pairedDevice);
      vi.stubGlobal("fetch", async (input: RequestInfo | URL) =>
        String(input).endsWith("/health") ? readyVault() : response({}),
      );
      await openPanel();
      const post = vi.spyOn(window.parent, "postMessage").mockImplementation(() => {});
      await fakeBrowser.storage.local.set({ ...pairedDevice, deviceCredential: "new-device" });
      await vi.waitFor(() =>
        expect(post).toHaveBeenCalledWith(
          { type: "printstash-panel-reset" },
          "https://www.printables.com",
        ),
      );
      expect(button("#capture").hidden).toBe(true);
    });

    it("offers the same tabs as the toolbar popup", async () => {
      await openPanel();

      button("#tab-history").click();

      expect(element("#view-history").hidden).toBe(false);
      expect(element("#view-capture").hidden).toBe(true);
    });

    it("leaves connection editing to the toolbar popup", async () => {
      await openPanel();

      expect(button("#settings-edit-connection").hidden).toBe(true);
    });
  });

  it("updates the launcher preview from Settings", async () => {
    await import("../popup.ts");
    await settle();
    button("#tab-settings").click();

    requiredElement('[name="launcher-variant"][value="edge-tab"]', HTMLInputElement).click();
    requiredElement('[name="launcher-corner"][value="top-left"]', HTMLInputElement).click();

    const preview = element("#launcher-preview");
    await vi.waitFor(() => expect(preview.dataset.variant).toBe("edge-tab"));
    expect(preview.dataset.corner).toBe("top-left");
  });

  it("locks the button style while the page button is off", async () => {
    await fakeBrowser.storage.local.set({ "launcher.enabled": false });
    await import("../popup.ts");
    button("#tab-settings").click();

    await vi.waitFor(() =>
      expect(requiredElement("#launcher-options", HTMLFieldSetElement).disabled).toBe(true),
    );
    expect(requiredElement("#launcher-enabled", HTMLInputElement).checked).toBe(false);
  });

  it("unlocks the button style when the page button is turned on", async () => {
    await fakeBrowser.storage.local.set({ "launcher.enabled": false });
    await import("../popup.ts");
    button("#tab-settings").click();
    const options = requiredElement("#launcher-options", HTMLFieldSetElement);
    await vi.waitFor(() => expect(options.disabled).toBe(true));

    requiredElement("#launcher-enabled", HTMLInputElement).click();

    await vi.waitFor(() => expect(options.disabled).toBe(false));
    const { launcherPreferences } = await import("../launcher-preferences.ts");
    expect((await launcherPreferences(fakeBrowser.storage).read()).enabled).toBe(true);
  });

  it("restores a hidden site from Settings", async () => {
    const origin = "https://www.thingiverse.com/*";
    fakeBrowser.tabs.query = vi
      .fn()
      .mockResolvedValue([{ url: "https://www.thingiverse.com/thing:763622" }]);
    await fakeBrowser.storage.local.set({
      ...pairedDevice,
      "panel-enabled:printstash-www.thingiverse.com": true,
    });
    const { launcherPreferences } = await import("../launcher-preferences.ts");
    const preferences = launcherPreferences(fakeBrowser.storage);
    await preferences.setSiteHidden(origin, true);
    vi.stubGlobal("fetch", async () => readyVault());
    await import("../popup.ts");
    await vi.waitFor(() => expect(button("#launcher-site").hidden).toBe(false));
    button("#tab-settings").click();
    expect(button("#launcher-site").textContent).toBe("Show on this site");

    button("#launcher-site").click();

    await vi.waitFor(() => expect(button("#launcher-site").textContent).toBe("Hide on this site"));
    expect((await preferences.read()).hiddenSites.has(origin)).toBe(false);
  });

  it("imports a direct URL through the supported server without opening review", async () => {
    const url = "https://models.example.com/clean.stl";
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([{ url, title: "clean.stl" }]);
    await fakeBrowser.storage.local.set(pairedDevice);
    const writes: Record<string, unknown>[] = [];
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input)).pathname;
      if (path.endsWith("/health"))
        return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
      if (path.endsWith("/capture-capabilities")) return response({ owner_user_id: 9 });
      if (path.endsWith("/capture-source-status")) return response([]);
      if (path.endsWith("/capture-status"))
        return response({
          state: "completed",
          completion: "complete",
          resulting_model_id: 37,
          collection_name: "Brackets",
        });
      if (init) writes.push(JSON.parse(stringBody(init)));
      return response({ id: 12 });
    });
    await import("../popup.ts");
    await vi.waitFor(() => {
      expect(button("#capture").textContent).toBe("Import");
      expect(button("#capture").disabled).toBe(false);
    });

    button("#capture").click();
    await vi.waitFor(() => expect(button("#open-inbox").textContent).toBe("Open in PrintStash"));

    expect(writes).toEqual([expect.objectContaining({ url, on_ready: "import" })]);
    expect(element("#status-title-text").textContent).toBe("Imported");
    expect(element("#receipt-outcome").textContent).toBe("Imported");
    expect(element("#receipt-collection").textContent).toBe("Brackets");
    expect(element("#receipt-contents-row").hidden).toBe(true);
    expect(button("#open-inbox").dataset.url).toBe("https://prints.example.com/models/37");
  });

  async function readyDirectImport(review: boolean) {
    const url = "https://models.example.com/tray.stl";
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([{ url }]);
    await fakeBrowser.storage.local.set({
      ...pairedDevice,
      "capture.review-before-importing": review,
    });
    const writes: unknown[] = [];
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input)).pathname;
      if (path.endsWith("/health"))
        return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
      if (path.endsWith("/capture-capabilities")) return response({ owner_user_id: 9 });
      if (path.endsWith("/capture-source-status")) return response([]);
      if (init?.method === "POST") writes.push(JSON.parse(stringBody(init)));
      return response({ id: 12 });
    });
    await import("../popup.ts");
    await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
    return writes;
  }

  it("follows review mode from another window before sending", async () => {
    const writes = await readyDirectImport(false);
    await fakeBrowser.storage.local.set({ "capture.review-before-importing": true });
    await vi.waitFor(() => expect(button("#capture").textContent).toBe("Send to Pending Imports"));
    button("#capture").click();
    await vi.waitFor(() =>
      expect(writes).toEqual([expect.objectContaining({ on_ready: "review" })]),
    );
  });

  it("follows direct import from another window", async () => {
    await readyDirectImport(true);
    expect(button("#capture").textContent).toBe("Send to Pending Imports");
    await fakeBrowser.storage.local.set({ "capture.review-before-importing": false });
    await vi.waitFor(() => expect(button("#capture").textContent).toBe("Import"));
    expect(requiredElement("#review-before-importing", HTMLInputElement).checked).toBe(false);
  });

  it("opens an already imported capture before sending another", async () => {
    fakeBrowser.tabs.query = vi
      .fn()
      .mockResolvedValue([{ url: "https://models.example.com/clean.stl" }]);
    await fakeBrowser.storage.local.set(pairedDevice);
    vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
      const path = new URL(String(input)).pathname;
      if (path.endsWith("/health"))
        return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
      if (path.endsWith("/capture-capabilities")) return response({ owner_user_id: 9 });
      return response([
        { id: 12, state: "completed", completion: "complete", resulting_model_id: 37 },
      ]);
    });
    await import("../popup.ts");
    await vi.waitFor(() =>
      expect(element("#status-title-text").textContent).toBe("Already in PrintStash"),
    );

    expect(button("#capture").hidden).toBe(true);
    expect(button("#open-inbox").dataset.url).toBe("https://prints.example.com/models/37");
    expect(button("#import-again").hidden).toBe(false);
  });

  describe("before the files are known", () => {
    const page = "https://www.printables.com/model/3161-3d-benchy";

    async function openModel(history: Promise<Response>, picture: typeof pagePicture = null) {
      await fakeBrowser.storage.local.set(pairedDevice);
      fakeBrowser.tabs.query = vi
        .fn()
        .mockResolvedValue([{ id: 42, title: "3D Benchy", url: page }]);
      pagePicture = picture;
      vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
        const path = new URL(String(input)).pathname;
        if (path.endsWith("/health"))
          return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
        if (path.endsWith("/capture-capabilities")) return response({ owner_user_id: 9 });
        return history;
      });
      await import("../popup.ts");
      await vi.waitFor(() => expect(element("#connection-title").textContent).toBe("Connected"));
    }

    it("waits for the server's answer instead of showing a form it may take back", async () => {
      const history = deferred<Response>();
      await openModel(history.promise);
      expect(element("#page").textContent).toBe("3D Benchy");
      expect(element("#capture-loading").hidden).toBe(false);
      expect(element("#import-panel").hidden).toBe(true);
      expect(button("#capture").hidden).toBe(true);

      history.resolve(response([]));

      await vi.waitFor(() => expect(element("#import-panel").hidden).toBe(false));
      expect(element("#capture-loading").hidden).toBe(true);
      expect(button("#capture").disabled).toBe(false);
    });

    it("holds the places the review will fill", async () => {
      await openModel(Promise.resolve(response([])));
      await vi.waitFor(() => expect(element("#import-panel").hidden).toBe(false));

      expect(element("#file-count").textContent).toBe("Not read yet");
      expect(element("#image-count").textContent).toBe("Not read yet");
      expect(button("#change-files").disabled).toBe(true);
      expect(button("#change-images").disabled).toBe(true);
    });

    it("shows the picture the page publishes", async () => {
      await openModel(Promise.resolve(response([])), {
        picture: "https://media.printables.com/benchy.png",
        describes: page,
      });

      await vi.waitFor(() =>
        expect(requiredElement("#page-thumb", HTMLImageElement).src).toBe(
          "https://media.printables.com/benchy.png",
        ),
      );
    });

    it("ignores the picture of the model the tab showed before", async () => {
      await openModel(Promise.resolve(response([])), {
        picture: "https://media.printables.com/other.png",
        describes: "https://www.printables.com/model/999-other",
      });
      await vi.waitFor(() => expect(element("#import-panel").hidden).toBe(false));

      expect(element("#page-thumb").hasAttribute("src")).toBe(false);
    });

    it.each(["http://media.printables.com/benchy.png", "javascript:alert(1)", "benchy.png"])(
      "ignores %s as a picture",
      async (picture) => {
        await openModel(Promise.resolve(response([])), { picture });
        await vi.waitFor(() => expect(element("#import-panel").hidden).toBe(false));

        expect(element("#page-thumb").hasAttribute("src")).toBe(false);
      },
    );
  });

  async function openExisting(item: Record<string, unknown>) {
    await fakeBrowser.storage.local.set(pairedDevice);
    vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
      const path = new URL(String(input)).pathname;
      if (path.endsWith("/health"))
        return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
      if (path.endsWith("/capture-capabilities")) return response({ owner_user_id: 9 });
      if (path.endsWith("/capture-upload")) return response({ recoverable: false });
      return response([{ id: 12, completion: null, ...item }]);
    });
    await import("../popup.ts");
    await vi.waitFor(() => expect(button("#open-inbox").hidden).toBe(false));
  }

  it.each([
    {
      made: { imported_models: 10, resulting_multipart_model_id: 4 },
      contents: "10 models, grouped",
    },
    { made: { imported_models: 1, resulting_model_id: 37 }, contents: "1 model" },
  ])("says where an earlier import went ($contents)", async ({ made, contents }) => {
    await openExisting({
      state: "completed",
      completion: "complete",
      collection_name: "Frog Box",
      updated_at: "2026-12-23T12:00:00",
      ...made,
    });

    expect(element("#receipt").hidden).toBe(false);
    expect(element("#receipt-outcome").textContent).toBe("Already in PrintStash");
    expect(element("#receipt-date").textContent).toContain("2026");
    expect(element("#receipt-collection").textContent).toBe("Frog Box");
    expect(element("#receipt-contents").textContent).toBe(contents);
  });

  it("leaves out what an older server does not report", async () => {
    await openExisting({ state: "completed", completion: "complete", resulting_model_id: 37 });

    expect(element("#receipt-outcome").textContent).toBe("Already in PrintStash");
    expect(element("#receipt-date").textContent).toBe("");
    expect(element("#receipt-collection-row").hidden).toBe(true);
    expect(element("#receipt-contents-row").hidden).toBe(true);
  });

  it("clears the receipt when importing again", async () => {
    await openExisting({ state: "completed", completion: "complete", resulting_model_id: 37 });

    button("#import-again").click();

    await vi.waitFor(() => expect(element("#receipt").hidden).toBe(true));
  });

  it.each([
    ["review", "Review in PrintStash"],
    ["captured", "Review in PrintStash"],
    ["resolving", "Open in PrintStash"],
    ["importing", "Open in PrintStash"],
  ])("opens %s without offering another import", async (state, action) => {
    await openExisting({ state });
    expect(button("#open-inbox").textContent).toBe(action);
    expect(button("#open-inbox").dataset.url).toBe(pairedVault + "/inbox/12");
    expect(element("#status").dataset.kind).not.toBe("success");
    expect(button("#import-again").hidden).toBe(true);
    expect(button("#capture").hidden).toBe(true);
  });

  it("opens the imported Model on return from Pending Imports", async () => {
    const item: Record<string, unknown> = { state: "review" };
    await openExisting(item);
    button("#open-inbox").click();
    expect(fakeBrowser.tabs.create).toHaveBeenCalledWith({ url: pairedVault + "/inbox/12" });
    Object.assign(item, { state: "completed", completion: "complete", resulting_model_id: 37 });
    changeVisibility(true);
    await settle();
    expect(button("#open-inbox").dataset.url).toBe(pairedVault + "/inbox/12");
    changeVisibility(false);
    await vi.waitFor(() =>
      expect(button("#open-inbox").dataset.url).toBe(pairedVault + "/models/37"),
    );
    expect(button("#import-again").hidden).toBe(false);
  });

  it("allows a new review after dismissal in PrintStash", async () => {
    await openExisting({ state: "review" });
    vi.stubGlobal("fetch", async () => response([]));
    changeVisibility(false);
    await vi.waitFor(() => expect(button("#open-inbox").hidden).toBe(true));
    expect(button("#capture").hidden).toBe(false);
    expect(button("#capture").disabled).toBe(false);
  });

  it("keeps the existing review link while the server is unreachable", async () => {
    await openExisting({ state: "review" });
    const unavailable = vi.fn(async () => response({}, 503));
    vi.stubGlobal("fetch", unavailable);
    changeVisibility(false);
    await vi.waitFor(() => expect(unavailable).toHaveBeenCalledTimes(1));
    await settle();
    expect(button("#open-inbox").dataset.url).toBe(pairedVault + "/inbox/12");
    expect(button("#capture").hidden).toBe(true);
  });

  it("takes partial imports to review from both tabs", async () => {
    await openExisting({ state: "completed", completion: "partial", resulting_model_id: 37 });
    expect(button("#open-inbox").dataset.url).toBe(pairedVault + "/inbox/12");
    expect(element("#status-message").textContent).toContain("Partially imported");
    button("#tab-history").click();
    await vi.waitFor(() => expect(element("#history-list").hidden).toBe(false));
    button("#history-list button").click();
    expect(fakeBrowser.tabs.create).toHaveBeenCalledWith({ url: pairedVault + "/inbox/12" });
  });

  it("offers to resume an interrupted browser upload without creating a duplicate", async () => {
    fakeBrowser.tabs.query = vi
      .fn()
      .mockResolvedValue([{ url: "https://www.printables.com/model/3161-3d-benchy" }]);
    await fakeBrowser.storage.local.set(pairedDevice);
    vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
      const path = new URL(String(input)).pathname;
      if (path.endsWith("/health"))
        return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
      if (path.endsWith("/capture-capabilities")) return response({ owner_user_id: 9 });
      if (path.endsWith("/12/capture-upload")) return response({ recoverable: true });
      return response([{ id: 12, state: "captured", completion: null }]);
    });
    await import("../popup.ts");
    await vi.waitFor(() => expect(button("#capture").textContent).toBe("Resume import"));
    expect(button("#capture").disabled).toBe(false);
    expect(button("#open-inbox").hidden).toBe(true);
  });

  it("asks for the missing Printables hosts in one prompt before starting a transfer", async () => {
    fakeBrowser.tabs.query = vi
      .fn()
      .mockResolvedValue([
        { id: 42, title: "3D Benchy", url: "https://www.printables.com/model/3161-3d-benchy" },
      ]);
    await fakeBrowser.storage.local.set(pairedDevice);
    const ungranted = ["https://*.printables.com/*", "https://media.prusaprinters.org/*"];
    fakeBrowser.permissions.contains = vi.fn(async ({ origins }: { origins: string[] }) =>
      origins.every((origin) => !ungranted.includes(origin)),
    );
    fakeBrowser.permissions.request = vi.fn().mockResolvedValue(false);
    const fetchImpl = vi.fn(async (input: RequestInfo | URL) => {
      const path = new URL(String(input)).pathname;
      if (path.endsWith("/health"))
        return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
      if (path.endsWith("/capture-capabilities")) return response({ owner_user_id: 9 });
      return response([]);
    });
    vi.stubGlobal("fetch", fetchImpl);
    await import("../popup.ts");
    await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));

    button("#capture").click();
    await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));

    expect(fakeBrowser.permissions.request).toHaveBeenCalledExactlyOnceWith({
      origins: ungranted,
    });
    expect(fetchImpl.mock.calls.some(([url]) => String(url).includes("/capture-sessions"))).toBe(
      false,
    );
  });

  it("shows the packaged release version in the popup footer", async () => {
    await import("../popup.ts");

    expect(element("#runtime-marker").textContent).toBe(`Version ${extensionVersion}`);
    expect(element("#runtime-marker").closest("footer")).toBe(element(".popup-footer"));
    expect(document.querySelector("header")?.textContent).not.toContain("protocol");
    expect(document.querySelector("header")?.textContent).not.toContain("diagnostics");
  });

  it("pairs a second browser with the chosen device name", async () => {
    const requests: Array<{ name: string }> = [];
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith("/browser-pairings/claim")) {
        requests.push(JSON.parse(String(init?.body)));
        return response({ credential: "second-device" });
      }
      return response({ status: "ok", name: "PrintStash" });
    });
    await import("../popup.ts");
    await settle();
    requiredElement("#vault", HTMLInputElement).value = "http://localhost:8000";
    requiredElement("#pairing-code", HTMLInputElement).value = "new-code";
    requiredElement("#device-name", HTMLInputElement).value = "MakerWorld validation";
    button("#connect").click();
    await settle();
    expect(requests).toEqual([{ code: "new-code", name: "MakerWorld validation" }]);
    expect(element("#connection-title").textContent).toBe("Connected");
  });

  describe("connecting to a server", () => {
    function fillPairing(vault: string) {
      requiredElement("#vault", HTMLInputElement).value = vault;
      requiredElement("#vault", HTMLInputElement).dispatchEvent(new Event("input"));
      requiredElement("#pairing-code", HTMLInputElement).value = "code";
      requiredElement("#device-name", HTMLInputElement).value = "Chrome";
    }
    const pairingServer = () =>
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).endsWith("/browser-pairings/claim")
          ? response({ credential: "device" })
          : response({ status: "ok", name: "PrintStash" }),
      );

    it("grants the server and every marketplace in one browser prompt", async () => {
      fakeBrowser.permissions.contains = vi.fn().mockResolvedValue(false);
      fakeBrowser.runtime.sendMessage = vi.fn().mockResolvedValue(false);
      vi.stubGlobal("fetch", pairingServer());
      await import("../popup.ts");
      await settle();
      expect(element("#marketplace-access-row").hidden).toBe(false);
      fillPairing("https://prints.example.com");
      button("#connect").click();
      await settle();

      expect(fakeBrowser.permissions.request).toHaveBeenCalledExactlyOnceWith({
        origins: ["https://prints.example.com/*", ...ALL_MARKETPLACE_ACCESS_ORIGINS],
      });
      // The background adds the page button when the grant arrives. The
      // request is stored, not messaged, so a popup Chrome closes keeps it.
      const intents = await fakeBrowser.storage.session.get(null);
      expect(
        Object.keys(intents).filter((key) => key.startsWith("panel-permission:")),
      ).toHaveLength(MARKETPLACE_ORIGINS.length);
      expect(fakeBrowser.runtime.sendMessage).not.toHaveBeenCalled();
      expect(element("#connection-title").textContent).toBe("Connected");
      // The popup survived the prompt, so nothing is held for later.
      expect(await fakeBrowser.storage.session.get("pendingConnection")).toEqual({});
    });

    it("finishes a connection whose popup closed for the browser prompt", async () => {
      // The previous popup asked for access and was closed before the answer.
      await fakeBrowser.storage.session.set({
        pendingConnection: {
          vault: "https://prints.example.com",
          candidates: ["https://prints.example.com"],
          pairingCode: "held-code",
          deviceName: "Chrome",
          expiresAt: Date.now() + 60_000,
        },
      });
      const claims: string[] = [];
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
          if (String(input).endsWith("/browser-pairings/claim")) {
            claims.push(JSON.parse(String(init?.body)).code);
            return response({ credential: "device" });
          }
          return response({ status: "ok", name: "PrintStash" });
        }),
      );
      await import("../popup.ts");
      for (let attempt = 0; attempt < 4; attempt += 1) await settle();

      expect(claims).toEqual(["held-code"]);
      expect(fakeBrowser.permissions.request).not.toHaveBeenCalled();
      expect(element("#connection-title").textContent).toBe("Connected");
      expect(await fakeBrowser.storage.session.get("pendingConnection")).toEqual({});
      expect((await fakeBrowser.storage.local.get("deviceCredential")).deviceCredential).toBe(
        "device",
      );
    });

    it("drops a held connection the browser never allowed", async () => {
      await fakeBrowser.storage.session.set({
        pendingConnection: {
          vault: "https://prints.example.com",
          candidates: ["https://prints.example.com"],
          pairingCode: "held-code",
          expiresAt: Date.now() + 60_000,
        },
      });
      fakeBrowser.permissions.contains = vi.fn().mockResolvedValue(false);
      const fetchImpl = vi.fn(async () => response({ status: "ok", name: "PrintStash" }));
      vi.stubGlobal("fetch", fetchImpl);
      await import("../popup.ts");
      await settle();

      expect(fetchImpl).not.toHaveBeenCalled();
      expect(await fakeBrowser.storage.session.get("pendingConnection")).toEqual({});
      expect(element("#connection-title").textContent).not.toBe("Connected");
    });

    it("keeps the server's access while the user signs in to its proxy", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn(async () => new Response("<html>Sign in</html>", { status: 401 })),
      );
      await import("../popup.ts");
      await settle();
      fillPairing("https://prints.example.com");
      button("#connect").click();
      await settle();

      expect(fakeBrowser.permissions.remove).not.toHaveBeenCalled();
    });

    it("drops access to an address that is not a PrintStash server", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn(async () => response({ status: "ok", name: "Router" })),
      );
      await import("../popup.ts");
      await settle();
      fillPairing("https://router.example.com");
      button("#connect").click();
      await settle();

      expect(fakeBrowser.permissions.remove).toHaveBeenCalledWith({
        origins: ["https://router.example.com/*"],
      });
    });

    it("asks for the server alone when marketplaces are switched off", async () => {
      fakeBrowser.permissions.contains = vi.fn().mockResolvedValue(false);
      fakeBrowser.runtime.sendMessage = vi.fn().mockResolvedValue(false);
      vi.stubGlobal("fetch", pairingServer());
      await import("../popup.ts");
      await settle();
      requiredElement("#marketplace-access", HTMLInputElement).checked = false;
      fillPairing("https://prints.example.com");
      button("#connect").click();
      await settle();

      expect(fakeBrowser.permissions.request).toHaveBeenCalledExactlyOnceWith({
        origins: ["https://prints.example.com/*"],
      });
      expect(fakeBrowser.runtime.sendMessage).not.toHaveBeenCalled();
    });

    it("hides the marketplace switch once every marketplace is granted", async () => {
      await import("../popup.ts");
      await settle();
      expect(element("#marketplace-access-row").hidden).toBe(true);
    });

    it("finds a LAN server over HTTPS when plain HTTP does not answer", async () => {
      const claims: string[] = [];
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: RequestInfo | URL) => {
          const url = String(input);
          if (url.startsWith("http://")) throw new TypeError("Failed to fetch");
          if (url.endsWith("/browser-pairings/claim")) {
            claims.push(url);
            return response({ credential: "device" });
          }
          return response({ status: "ok", name: "PrintStash" });
        }),
      );
      await import("../popup.ts");
      await settle();
      fillPairing("nas.lan:3470");
      button("#connect").click();
      for (let attempt = 0; attempt < 4; attempt += 1) await settle();

      expect(fakeBrowser.permissions.request).toHaveBeenCalledExactlyOnceWith({
        origins: ["http://nas.lan/*", "https://nas.lan/*"],
      });
      // The pairing code is claimed once, at the address that answered.
      expect(claims).toEqual(["https://nas.lan:3470/api/v1/browser-pairings/claim"]);
      expect((await fakeBrowser.storage.local.get("vault")).vault).toBe("https://nas.lan:3470");
      expect(fakeBrowser.permissions.remove).toHaveBeenCalledWith({
        origins: ["http://nas.lan/*"],
      });
    });

    it("waits for confirmation before plain HTTP beyond the local network", async () => {
      const fetchImpl = pairingServer();
      vi.stubGlobal("fetch", fetchImpl);
      await import("../popup.ts");
      await settle();
      fillPairing("http://prints.example.com");
      button("#connect").click();
      await settle();

      expect(element("#plain-http").hidden).toBe(false);
      expect(element("#plain-http-detail").textContent).toContain("unencrypted");
      expect(fetchImpl).not.toHaveBeenCalled();
      expect(fakeBrowser.permissions.request).not.toHaveBeenCalled();

      requiredElement("#plain-http-confirm", HTMLInputElement).checked = true;
      button("#connect").click();
      await settle();
      expect(element("#connection-title").textContent).toBe("Connected");
    });

    it("offers the sign-in page when a proxy answers instead of PrintStash", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn(async () => new Response("<html>Sign in</html>", { status: 401 })),
      );
      await import("../popup.ts");
      await settle();
      fillPairing("https://prints.example.com");
      button("#connect").click();
      await settle();

      expect(element("#connection-feedback").textContent).toContain("sign-in page");
      expect(button("#open-server").hidden).toBe(false);
      button("#open-server").click();
      expect(fakeBrowser.tabs.create).toHaveBeenCalledWith({ url: "https://prints.example.com" });
    });
  });

  it.each([
    { input: "localhost:8000", expected: "http://localhost:8000" },
    { input: "127.0.0.1:3000", expected: "http://127.0.0.1:3000" },
    { input: "192.168.1.20:8000", expected: "http://192.168.1.20:8000" },
    { input: "https://prints.example.com", expected: "https://prints.example.com" },
  ])(
    "submits supported Vault addresses through native form validation: $input",
    async ({ input, expected }) => {
      vi.stubGlobal(
        "fetch",
        vi.fn<typeof fetch>(async () =>
          response({
            status: "ok",
            name: "PrintStash",
            credential: "test-device-credential",
          }),
        ),
      );
      await import("../popup.ts");
      await settle();
      requiredElement("#vault", HTMLInputElement).value = input;
      requiredElement("#pairing-code", HTMLInputElement).value = "test-pairing-code";

      button("#connect").click();
      await settle();

      expect(element("#connection-title").textContent).toBe("Connected");
      expect(element("#page-context").hidden).toBe(false);
      expect(await fakeBrowser.storage.local.get(["vault", "deviceCredential"])).toEqual({
        vault: expected,
        deviceCredential: "test-device-credential",
      });
    },
  );

  it.each(["stored", "new pairing"])(
    "displays paired browser readiness without inventing a user role: %s",
    async (mode) => {
      if (mode === "stored") {
        await fakeBrowser.storage.local.set({
          vault: "https://prints.example.com",
          deviceCredential: "device-secret",
        });
      }
      const fetchImpl = vi.fn<typeof fetch>(async (input) => {
        if (String(input).endsWith("/health"))
          return response({ status: "ok", name: "PrintStash" });
        if (String(input).endsWith("/browser-pairings/claim"))
          return response({ credential: "device-secret", device: { id: 3, name: "Browser" } });
        throw new Error("Unexpected readiness request");
      });
      vi.stubGlobal("fetch", fetchImpl);
      await import("../popup.ts");
      await settle();
      if (mode === "new pairing") {
        requiredElement("#vault", HTMLInputElement).value = "https://prints.example.com";
        requiredElement("#pairing-code", HTMLInputElement).value = "pairing-code";
        button("#connect").click();
        await settle();
      }

      expect(element("#connection-title").textContent).toBe("Connected");
      expect(element("#connection-detail").textContent).toBe("Paired browser · prints.example.com");
      expect(element("#import-panel").hidden).toBe(false);
      expect(button("#capture").disabled).toBe(false);
      expect(fetchImpl.mock.calls.map(([url]) => String(url))).toEqual([
        "https://prints.example.com/api/v1/health",
        ...(mode === "new pairing"
          ? ["https://prints.example.com/api/v1/browser-pairings/claim"]
          : []),
      ]);
    },
  );

  it.each([
    { isSuperuser: true, role: "Admin" },
    { isSuperuser: false, role: "Member" },
  ])("preserves the verified legacy account role: $role", async ({ isSuperuser, role }) => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "legacy-key",
    });
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>(async (input) => {
        if (String(input).endsWith("/health"))
          return response({ status: "ok", name: "PrintStash" });
        if (String(input).endsWith("/login")) return response({ access_token: "vault-jwt" });
        if (String(input).endsWith("/me"))
          return response({ username: "owner", is_superuser: isSuperuser });
        throw new Error("Unexpected account request");
      }),
    );
    await import("../popup.ts");
    await settle();

    expect(element("#connection-title").textContent).toBe("Connected");
    expect(element("#connection-detail").textContent).toBe(`owner · prints.example.com · ${role}`);
    expect(button("#capture").disabled).toBe(false);
  });

  it("keeps an empty Vault address required", () => {
    const input = requiredElement("#vault", HTMLInputElement);

    input.value = "";

    expect(input.checkValidity()).toBe(false);
    expect(input.validity.valueMissing).toBe(true);
  });

  it("keeps first-run setup focused on pairing", async () => {
    await import("../popup.ts");
    await settle();

    expect(element("#connection-panel").hidden).toBe(false);
    expect(element("#page-context").hidden).toBe(true);
    expect(element("#import-panel").hidden).toBe(true);
    expect(requiredElement("#pairing-method", HTMLInputElement).checked).toBe(true);
  });

  it.each([
    { method: "pairing", selector: "#pairing-method", credentials: ["pairing-code"] },
    { method: "API key", selector: "#api-key-method", credentials: ["username", "key"] },
  ])("puts the browser name last in $method setup", async ({ selector, credentials }) => {
    await import("../popup.ts");
    await settle();

    requiredElement(selector, HTMLInputElement).click();

    const inputs = element("#connection-form").querySelectorAll("input");
    expect(
      [...inputs].filter((input) => !input.closest("[hidden]")).map((input) => input.id),
    ).toEqual(["vault", "pairing-method", "api-key-method", ...credentials, "device-name"]);
  });

  it("describes the disconnected state using server terminology", async () => {
    await import("../popup.ts");

    await vi.waitFor(() =>
      expect(element("#connection-detail").textContent).toBe(
        "Connect a PrintStash server to start importing.",
      ),
    );
  });

  it.each([
    {
      method: "API key",
      previous: "#pairing-method",
      selector: "#api-key-method",
      visible: "#api-key-fields",
      hidden: "#pairing-fields",
    },
    {
      method: "pairing code",
      previous: "#api-key-method",
      selector: "#pairing-method",
      visible: "#pairing-fields",
      hidden: "#api-key-fields",
    },
  ])(
    "shows credential fields for the selected $method method",
    async ({ previous, selector, visible, hidden }) => {
      await import("../popup.ts");
      await settle();
      requiredElement(previous, HTMLInputElement).click();

      requiredElement(selector, HTMLInputElement).click();

      expect(element(visible).hidden).toBe(false);
      expect(element(hidden).hidden).toBe(true);
    },
  );

  it("shows the API key method for prepared legacy setup", async () => {
    const vault = "https://prints.example.com";
    const now = Date.parse("2026-01-01T00:00:00Z");
    vi.spyOn(Date, "now").mockReturnValue(now);
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([{ id: 42, url: vault }]);
    fakeBrowser.permissions.contains = vi.fn().mockResolvedValue(false);
    fakeBrowser.scripting.executeScript = vi.fn().mockResolvedValue([
      {
        result: JSON.stringify({
          version: 1,
          vault,
          username: "owner",
          apiKey: "test-key",
          expiresAt: now + 60_000,
        }),
      },
    ]);

    await import("../popup.ts");
    await settle();

    expect(requiredElement("#api-key-method", HTMLInputElement).checked).toBe(true);
    expect(element("#api-key-fields").hidden).toBe(false);
    expect(requiredElement("#username", HTMLInputElement).value).toBe("owner");
    expect(button("#connect").textContent).toBe("Finish setup");
    expect(element("#status-message").textContent).toBe(
      "Setup received. Choose Finish setup to approve access to this server.",
    );
  });

  const pairedDevice = { vault: "https://prints.example.com", deviceCredential: "test-device" };

  function sourceUpdate(
    provider = "printables",
    itemId = "3161",
    sender = { id: fakeBrowser.runtime.id, url: fakeBrowser.runtime.getURL("/popup.html?tab=42") },
  ) {
    return fakeBrowser.runtime.onMessage.trigger(
      { type: "printstash-source-updated", provider, itemId },
      sender,
    );
  }
  const readyVault = () => response({ status: "ok", name: "PrintStash" });

  it("asks to pair again when the server no longer knows this browser", async () => {
    // A reset or reinstalled server answers its health check but rejects the
    // old pairing. Saying so at once beats a review that fails on Import.
    await fakeBrowser.storage.local.set(pairedDevice);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const path = new URL(String(input)).pathname;
        if (path.endsWith("/health"))
          return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
        if (path.endsWith("/capture-capabilities")) return new Response(null, { status: 401 });
        throw new Error(`Unexpected request: ${path}`);
      }),
    );
    await import("../popup.ts");
    await vi.waitFor(() =>
      expect(element("#connection-title").textContent).toBe("Connection problem"),
    );
    expect(element("#connection-detail").textContent).toBe(
      "Reconnect PrintStash to continue importing.",
    );
    expect(element("#connection-panel").hidden).toBe(false);
    expect(button("#capture").disabled).toBe(true);
    // The saved server stays so pairing again needs only a new code.
    expect(await fakeBrowser.storage.local.get()).toMatchObject(pairedDevice);
  });

  it("keeps the connection when the capture settings fail for another reason", async () => {
    await fakeBrowser.storage.local.set(pairedDevice);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const path = new URL(String(input)).pathname;
        if (path.endsWith("/health"))
          return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
        if (path.endsWith("/capture-capabilities")) return new Response(null, { status: 503 });
        throw new Error(`Unexpected request: ${path}`);
      }),
    );
    await import("../popup.ts");
    await vi.waitFor(() => expect(element("#connection-title").textContent).toBe("Connected"));
    await settle();
    expect(element("#connection-title").textContent).toBe("Connected");
  });

  it("identifies the server when connection permission is denied", async () => {
    fakeBrowser.permissions.request = vi.fn().mockResolvedValue(false);
    await import("../popup.ts");
    await settle();
    requiredElement("#vault", HTMLInputElement).value = pairedDevice.vault;
    requiredElement("#pairing-code", HTMLInputElement).value = "test-pairing-code";

    button("#connect").click();

    await vi.waitFor(() =>
      expect(element("#connection-feedback").textContent).toBe(
        "Permission to contact this PrintStash server was not granted.",
      ),
    );
  });

  it("asks to reconnect the server when a saved permission is missing", async () => {
    await fakeBrowser.storage.local.set(pairedDevice);
    fakeBrowser.permissions.contains = vi.fn().mockResolvedValue(false);

    await import("../popup.ts");

    await vi.waitFor(() =>
      expect(element("#connection-feedback").textContent).toBe(
        "Reconnect this server to restore its browser permission.",
      ),
    );
  });

  it.each([
    {
      state: "checking",
      label: "Checking…",
      stored: pairedDevice,
      health: () => deferred<Response>().promise,
    },
    { state: "disconnected", label: "Not connected", stored: {}, health: readyVault },
    { state: "connected", label: "Connected", stored: pairedDevice, health: readyVault },
    {
      state: "error",
      label: "Connection problem",
      stored: pairedDevice,
      health: () => response({}, 503),
    },
  ])("announces $state in the header pill", async ({ state, label, stored, health }) => {
    await fakeBrowser.storage.local.set(stored);
    vi.stubGlobal("fetch", async () => health());

    await import("../popup.ts");

    await vi.waitFor(() => expect(element("#connection-status").dataset.state).toBe(state));
    expect(
      element("header #connection-status[aria-live='polite'] #connection-title").textContent,
    ).toBe(label);
  });

  it("shows capture suggestions when connected", async () => {
    await fakeBrowser.storage.local.set(pairedDevice);
    vi.stubGlobal("fetch", async () => readyVault());

    await import("../popup.ts");
    await vi.waitFor(() => expect(element("#import-panel").hidden).toBe(false));

    const suggestions = requiredElement("#capture-preferences", HTMLFieldSetElement);
    expect(suggestions.disabled).toBe(false);
    expect(suggestions.querySelector("legend")?.textContent).toBe("Suggestions for review");
    expect(
      [...suggestions.querySelectorAll("input, select, button")]
        .filter((item) => !item.closest("[hidden]"))
        .map((item) => item.id),
    ).toEqual(["capture-collection", "capture-tags", "capture-cover"]);
  });

  it("visibly labels each suggestion input", async () => {
    await fakeBrowser.storage.local.set(pairedDevice);
    vi.stubGlobal("fetch", async () => readyVault());

    await import("../popup.ts");
    await vi.waitFor(() => expect(element("#import-panel").hidden).toBe(false));

    const controls = document.querySelectorAll<HTMLInputElement | HTMLSelectElement>(
      "#capture-preferences input, #capture-preferences select",
    );

    expect(
      [...controls].map((control) =>
        [...(control.labels ?? [])]
          .filter((label) => !label.closest("[hidden], .visually-hidden"))
          .map((label) => label.textContent?.trim()),
      ),
    ).toEqual([[], [], ["Collection"], ["Tags"], ["Add cover image"]]);
  });

  describe.each([
    { id: "manual-file", nameId: "manual-file-name", action: "Choose file", ext: "stl" },
    { id: "capture-cover", nameId: "capture-cover-name", action: "Add cover image", ext: "png" },
  ])("$id picker", ({ id, nameId, action, ext }) => {
    it("labels the visually hidden native input", () => {
      const input = requiredElement(`#${id}.visually-hidden[type="file"]`, HTMLInputElement);

      expect(input.labels?.item(0)?.textContent).toBe(action);
    });

    it("shows the selected filename as text", async () => {
      await import("../popup.ts");
      const input = requiredElement(`#${id}`, HTMLInputElement);
      const file = new File(["file"], `<part>.${ext}`);
      Object.defineProperty(input, "files", { value: [file] });

      input.dispatchEvent(new Event("change"));

      expect(element(`#${nameId}`).textContent).toBe(file.name);
    });

    it("restores the empty filename after the selection clears", async () => {
      await import("../popup.ts");
      const input = requiredElement(`#${id}`, HTMLInputElement);
      const files = [new File(["file"], `part.${ext}`)];
      Object.defineProperty(input, "files", { value: files });
      input.dispatchEvent(new Event("change"));

      files.pop();
      input.dispatchEvent(new Event("change"));

      if (id === "capture-cover") {
        expect(element(`#${nameId}`).hidden).toBe(true);
        expect(button("#remove-cover").hidden).toBe(true);
      } else {
        expect(element(`#${nameId}`).textContent).toBe("No file selected");
      }
    });
  });

  it("clears the cover through its Remove action", async () => {
    await fakeBrowser.storage.local.set(pairedDevice);
    vi.stubGlobal("fetch", async () => readyVault());
    await import("../popup.ts");
    await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
    const input = requiredElement("#capture-cover", HTMLInputElement);
    const files = [new File(["image"], "cover.png", { type: "image/png" })];
    Object.defineProperty(input, "files", { value: files });
    const clear = vi.spyOn(input, "value", "set").mockImplementation(() => {
      files.length = 0;
    });
    input.dispatchEvent(new Event("change"));
    expect(button("#remove-cover").hidden).toBe(false);

    button("#remove-cover").click();

    expect(clear).toHaveBeenCalledWith("");
    expect(button("#remove-cover").hidden).toBe(true);
    expect(element("#capture-cover-name").hidden).toBe(true);
  });

  it("shows the allowed cover formats when validation fails", async () => {
    await import("../popup.ts");
    await settle();
    const input = requiredElement("#capture-cover", HTMLInputElement);
    Object.defineProperty(input, "files", {
      value: [new File(["mesh"], "part.stl", { type: "model/stl" })],
    });

    input.dispatchEvent(new Event("change"));

    expect(element("#cover-error").hidden).toBe(false);
    expect(element("#cover-error").textContent).toBe(
      "Choose a JPEG, PNG or WebP cover up to 15 MiB.",
    );
    expect(input.getAttribute("aria-invalid")).toBe("true");
    expect(URL.createObjectURL).not.toHaveBeenCalled();
    expect(requiredElement("#page-thumb", HTMLImageElement).hidden).toBe(true);
  });

  it.each([
    { label: "setup", state: "disconnected", stored: {}, action: "Pair browser" },
    { label: "capture", state: "connected", stored: pairedDevice, action: "Send to PrintStash" },
  ])("shows a single primary action during $label", async ({ state, stored, action }) => {
    await fakeBrowser.storage.local.set(stored);
    vi.stubGlobal("fetch", async () => readyVault());

    await import("../popup.ts");
    await vi.waitFor(() => expect(element("#connection-status").dataset.state).toBe(state));

    const buttons = document.querySelectorAll<HTMLButtonElement>("button.primary");
    expect(
      [...buttons].filter((item) => !item.closest("[hidden]")).map((item) => item.textContent),
    ).toEqual([action]);
  });

  describe("capture feedback", () => {
    beforeEach(async () => {
      await fakeBrowser.storage.local.set({
        vault: "https://prints.example.com",
        deviceCredential: "test-device",
      });
      fakeBrowser.tabs.query = vi
        .fn()
        .mockResolvedValue([{ id: 42, title: "Part", url: "https://models.example.com/part.stl" }]);
    });

    it("shows the direct filename with its host as a subtitle", async () => {
      fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
        {
          title: "Browser-generated page title",
          url: "https://models.example.com/my%20part.stl",
        },
      ]);
      vi.stubGlobal("fetch", async () => readyVault());
      await import("../popup.ts");
      await vi.waitFor(() => expect(element("#page-context").hidden).toBe(false));

      expect(element("#page").textContent).toBe("my part.stl");
      expect(element("#page-host").textContent).toBe("models.example.com");
      expect(element("#page-host").hidden).toBe(false);
    });

    it("offers manual attachment when PrintStash refuses a private direct URL", async () => {
      const privateUrl = "http://192.168.1.42/part.stl";
      fakeBrowser.tabs.query = vi.fn().mockResolvedValue([{ url: privateUrl }]);
      const uploads: FormData[] = [];
      vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
        if (url.endsWith("/health")) return readyVault();
        if (url.endsWith("/browser-upload") && init?.body instanceof FormData) {
          uploads.push(init.body);
          return response({ id: 53 }, 201);
        }
        return response({ detail: "url_target_not_public" }, 400);
      });
      await import("../popup.ts");
      await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));

      button("#capture").click();
      await vi.waitFor(() => expect(element("#manual-file-panel").hidden).toBe(false));
      expect(element("#status-message").textContent).toBe(
        "PrintStash can't download from local or private addresses. Download the file and attach it instead.",
      );
      expect(element("#status-code").textContent).toBe("url_target_not_public");

      const input = requiredElement("#manual-file", HTMLInputElement);
      const file = new File(["mesh"], "part.stl", { type: "model/stl" });
      Object.defineProperty(input, "files", { value: { item: () => file, 0: file, length: 1 } });
      input.dispatchEvent(new Event("change"));
      button("#capture").click();
      await vi.waitFor(() =>
        expect(button("#open-inbox").dataset.url).toBe("https://prints.example.com/inbox/53"),
      );
      expect(uploads).toHaveLength(1);
      expect(uploads[0].get("source_url")).toBe(privateUrl);
      expect(await (uploads[0].get("file") as File).text()).toBe("mesh");
    });

    it("offers review from the capture confirmation", async () => {
      vi.stubGlobal("fetch", async (url: string) =>
        url.endsWith("/health")
          ? response({ status: "ok", name: "PrintStash" })
          : response({ id: 42 }),
      );
      await import("../popup.ts");
      await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));

      button("#capture").click();
      await vi.waitFor(() => expect(element("#status").dataset.kind).toBe("success"));

      expect(
        element("#status[role='status'][aria-live='polite'] #status-title").textContent?.trim(),
      ).toBe("Sent to Pending Imports");
      expect(element("#status-message").hidden).toBe(true);
      const review = button("#open-inbox");
      expect(review.textContent).toBe("Review in PrintStash");
      expect(element("#import-panel").hidden).toBe(true);
      expect(button("#capture").hidden).toBe(true);
      expect(document.activeElement).toBe(review);
      expect(review.hidden).toBe(false);
      review.click();
      expect(fakeBrowser.tabs.create).toHaveBeenCalledWith({
        url: "https://prints.example.com/inbox/42",
      });
    });

    it("renders a decorative SVG check on success", async () => {
      vi.stubGlobal("fetch", async (url: string) =>
        url.endsWith("/health") ? readyVault() : response({ id: 42 }),
      );
      await import("../popup.ts");
      await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));

      button("#capture").click();
      await vi.waitFor(() => expect(element("#status").dataset.kind).toBe("success"));

      expect(
        document.querySelector('#receipt:not([hidden]) [aria-hidden="true"] > svg path'),
      ).toBeInstanceOf(SVGElement);
    });

    it.each([
      ["capture_not_pending", "capture_not_pending"],
      ["Import failed.", "capture_failed"],
      [["validation detail"], "capture_failed"],
    ])("shows the safe server diagnostic for %s", async (detailValue, expectedCode) => {
      vi.stubGlobal("fetch", async (url: string) =>
        url.endsWith("/health")
          ? response({ status: "ok", name: "PrintStash" })
          : response({ detail: detailValue }, 503),
      );
      await import("../popup.ts");
      await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));

      button("#capture").click();
      await vi.waitFor(() => expect(element("#status").dataset.kind).toBe("error"));

      expect(element("#status-message").hidden).toBe(false);
      const details = element("#status-details");
      expect(details.hidden).toBe(false);
      expect(details.previousElementSibling).toBe(element("#status-message"));
      expect(details.textContent?.trim()).toBe(`Code: ${expectedCode}`);
      expect(element("#status-code").textContent).toBe(expectedCode);
    });
  });

  it("asks users to keep the popup open during a transfer", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      deviceCredential: "test-device-credential",
    });
    fakeBrowser.tabs.query = vi
      .fn()
      .mockResolvedValue([
        { id: 42, title: "Part.stl", url: "https://models.example.com/part.stl" },
      ]);
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>(async () => response({ status: "ok", name: "PrintStash", id: 1 })),
    );
    await import("../popup.ts");
    await settle();

    button("#capture").click();

    expect(element("#import-hint").textContent).toContain(
      "Keep this popup open until it finishes.",
    );
    expect(button("#capture").disabled).toBe(true);
    await settle();
  });

  it.each([
    {
      vault: "http://[",
      code: "test-code",
      method: "#pairing-method",
      message: "Vault URL is invalid.",
    },
    {
      vault: "ftp://prints.example.com",
      code: "test-code",
      method: "#pairing-method",
      message: "Vault URL must use HTTP or HTTPS.",
    },
    {
      vault: "https://prints.example.com",
      code: "",
      method: "#pairing-method",
      message: "Enter a pairing code.",
    },
    {
      vault: "https://prints.example.com",
      code: "unused-pairing-code",
      method: "#api-key-method",
      message: "Enter your username and named API key.",
    },
  ])("explains invalid connection input: $message", async ({ vault, code, method, message }) => {
    const fetchImpl = vi.fn<typeof fetch>();
    vi.stubGlobal("fetch", fetchImpl);
    await import("../popup.ts");
    await settle();
    requiredElement(method, HTMLInputElement).click();
    requiredElement("#vault", HTMLInputElement).value = vault;
    requiredElement("#pairing-code", HTMLInputElement).value = code;

    button("#connect").click();
    await settle();

    expect(element("#connection-title").textContent).toBe("Not connected");
    expect(element("#connection-feedback").textContent).toBe(message);
    expect(fetchImpl).not.toHaveBeenCalled();
    expect(await fakeBrowser.storage.local.get()).toEqual({});
  });

  it("exposes local help from the popup", () => {
    const link = requiredElement("#help-link", HTMLAnchorElement);

    expect(link.getAttribute("href")).toBe("help.html");
    expect(link.target).toBe("_blank");
    expect(link.rel).toContain("noopener");
    expect(link.textContent).toBe("Help & privacy");
  });

  it("associates recovery guidance with the local file picker", () => {
    expect(element("#manual-file").getAttribute("aria-describedby")).toBe(
      "status-message manual-file-name",
    );
    expect(element("#capture-action-bar #status").getAttribute("aria-live")).toBe("polite");
  });

  it.each(["denied", "request failed", "check failed"])(
    "keeps the short title on the file access recovery screen (%s)",
    async (problem) => {
      await fakeBrowser.storage.local.set(pairedDevice);
      fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
        {
          id: 21,
          title: "Cable-Clip・Archivo STL Gratis para Impresión 3D・Cults",
          url: "https://cults3d.com/es/modelo-3d/casa/cable-clip",
        },
      ]);
      fakeBrowser.scripting.executeScript = vi
        .fn()
        .mockResolvedValue([{ result: "https://cults3d.com/en/3d-model/home/cable-clip" }]);
      vi.stubGlobal("fetch", async () => readyVault());
      await import("../popup.ts");
      await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
      expect(element("#page").textContent).toBe("Cable-Clip");
      fakeBrowser.permissions.contains =
        problem === "check failed"
          ? vi.fn().mockRejectedValue(new Error("private browser detail"))
          : vi.fn().mockResolvedValue(false);
      fakeBrowser.permissions.request =
        problem === "request failed"
          ? vi.fn().mockRejectedValue(new Error("private browser detail"))
          : vi.fn().mockResolvedValue(false);
      button("#capture").click();
      await vi.waitFor(() => expect(element("#manual-file-panel").hidden).toBe(false));
      expect(element("#page").textContent).toBe("Cable-Clip");
      expect(button("#capture").textContent).toBe("Check for files again");
      expect(element("#status-message").textContent).toContain("Check for files again");
      expect(element("#status").textContent).not.toMatch(/cors_failure|private browser detail/i);
    },
  );

  it("reports a safe code and falls back when Printables permission checking times out", async () => {
    vi.stubGlobal("__PRINTSTASH_CAPTURE_TIMEOUT_MS__", 5);
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      throw new Error("unexpected provider request");
    });
    vi.stubGlobal("fetch", fetchImpl);
    fakeBrowser.scripting.executeScript = vi.fn().mockResolvedValue([{ result: null }]);

    await import("../popup.ts");
    await settle();
    vi.mocked(fakeBrowser.scripting.executeScript).mockClear();
    fetchImpl.mockClear();
    fakeBrowser.permissions.contains = vi.fn(({ origins }: { origins: string[] }) =>
      origins.includes("https://*.printables.com/*")
        ? new Promise<boolean>(() => {})
        : Promise.resolve(true),
    );
    button("#capture").click();
    await new Promise((resolve) => setTimeout(resolve, 20));

    expect(element("#manual-file-panel").hidden).toBe(false);
    expect(element("#status").textContent).toContain("capture_permission_contains_timeout");
    expect(element("#status-message").textContent).toContain("Check for files again");
    expect(fetchImpl.mock.calls.some(([url]) => url.includes("api.printables.com"))).toBe(false);
    expect(fakeBrowser.scripting.executeScript).not.toHaveBeenCalled();
  });

  it("allows time to read the native provider permission prompt", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_test",
    });
    const permission = deferred<boolean>();
    fakeBrowser.permissions.contains = vi.fn(
      async ({ origins }: { origins: string[] }) => !origins.includes("https://*.printables.com/*"),
    );
    fakeBrowser.permissions.request = vi.fn(() => permission.promise);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
        if (url.endsWith("/login")) return response({ access_token: "test-jwt" });
        if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
        throw new Error("unexpected request");
      }),
    );
    await import("../popup.ts");
    await settle();
    vi.useFakeTimers();
    try {
      button("#capture").click();
      await vi.advanceTimersByTimeAsync(11_000);
      expect(button("#capture").disabled).toBe(true);
      expect(element("#status").textContent).not.toContain("timed out");
      permission.resolve(false);
      await vi.advanceTimersByTimeAsync(0);
      expect(button("#capture").disabled).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("cancels a running import, ignoring its late result", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_test",
    });
    const pageRead = deferred<unknown>();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
        if (url.endsWith("/login")) return response({ access_token: "test-jwt" });
        if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
        throw new Error(`Unexpected request: ${url}`);
      }),
    );
    await import("../popup.ts");
    await settle();
    expect(button("#cancel-import").hidden).toBe(true);
    fakeBrowser.scripting.executeScript = vi.fn(() => pageRead.promise) as never;

    button("#capture").click();
    await settle();
    expect(button("#capture").disabled).toBe(true);
    expect(button("#cancel-import").hidden).toBe(false);

    button("#cancel-import").click();
    expect(element("#status").textContent).toContain("Import cancelled.");
    expect(button("#capture").disabled).toBe(false);
    expect(button("#cancel-import").hidden).toBe(true);

    pageRead.resolve([{ frameId: 0, result: { pageTitle: "Late", jsonLd: [] } }]);
    await settle();
    expect(element("#status").textContent).toContain("Import cancelled.");
    expect(element("#candidate-panel").hidden).toBe(true);
    expect(element("#manual-file-panel").hidden).toBe(true);
  });

  it("reports a safe code when visible capture execution rejects or times out", async () => {
    vi.stubGlobal("__PRINTSTASH_CAPTURE_TIMEOUT_MS__", 5);
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      throw new Error("unexpected provider request");
    });
    vi.stubGlobal("fetch", fetchImpl);
    fakeBrowser.scripting.executeScript = vi.fn().mockResolvedValue([{ result: null }]);
    await import("../popup.ts");
    await settle();
    vi.mocked(fakeBrowser.scripting.executeScript).mockClear();
    fakeBrowser.scripting.executeScript = vi
      .fn()
      .mockRejectedValue(
        new Error("provider payload https://api.printables.com/graphql/ Bearer secret-token"),
      );
    button("#capture").click();
    await settle();

    expect(element("#status").textContent).toContain("capture_visible_capture_failed");
    expect(element("#status").textContent).not.toContain("secret-token");
  });

  it("reports a safe timeout code when visible capture execution hangs", async () => {
    vi.stubGlobal("__PRINTSTASH_CAPTURE_TIMEOUT_MS__", 5);
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      throw new Error("unexpected provider request");
    });
    vi.stubGlobal("fetch", fetchImpl);
    fakeBrowser.scripting.executeScript = vi.fn().mockResolvedValue([{ result: null }]);
    await import("../popup.ts");
    await settle();
    vi.mocked(fakeBrowser.scripting.executeScript).mockClear();
    vi.mocked(fakeBrowser.scripting.executeScript).mockImplementation(
      () => new Promise<never>(() => {}),
    );
    button("#capture").click();
    await new Promise((resolve) => setTimeout(resolve, 20));

    expect(element("#status").textContent).toContain("capture_visible_capture_timeout");
  });

  it("reports provider-specific metadata stage codes without exposing provider payloads", async () => {
    vi.stubGlobal("__PRINTSTASH_CAPTURE_TIMEOUT_MS__", 5);
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    const printablesFetch = vi.fn(async (url: string) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      if (url === "https://api.printables.com/graphql/")
        return response({ error: "provider secret" }, 400);
      throw new Error("unexpected request");
    });
    vi.stubGlobal("fetch", printablesFetch);
    fakeBrowser.scripting.executeScript = vi
      .fn()
      .mockResolvedValueOnce([{ result: null }])
      .mockResolvedValueOnce([{ result: { pageTitle: "3DBenchy", jsonLd: [] } }]);
    await import("../popup.ts");
    await settle();
    button("#capture").click();
    await settle();

    expect(element("#status").textContent).toContain("printables_metadata_http");
    expect(element("#status").textContent).not.toContain("provider secret");
  });

  it("reports MakerWorld metadata stage failures with a stable code", async () => {
    vi.stubGlobal("__PRINTSTASH_CAPTURE_TIMEOUT_MS__", 5);
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    fakeBrowser.tabs.query = vi
      .fn()
      .mockResolvedValue([
        { id: 42, title: "Calibration cube", url: "https://makerworld.com/en/models/1234-cube" },
      ]);
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      throw new Error("unexpected MakerWorld metadata request");
    });
    vi.stubGlobal("fetch", fetchImpl);
    fakeBrowser.scripting.executeScript = vi
      .fn()
      .mockResolvedValueOnce([{ result: null }])
      .mockResolvedValueOnce([{ result: { pageTitle: "Calibration cube", jsonLd: [] } }])
      .mockResolvedValueOnce([{ result: { ok: false, code: "request_failed" } }]);
    await import("../popup.ts");
    await settle();
    button("#capture").click();
    await settle();
    expect(element("#status").textContent).toContain("makerworld_metadata_http");
  });

  it("fetches Printables metadata from the extension context with narrow permission and no MAIN metadata seam", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    fakeBrowser.permissions.contains = vi.fn(
      async ({ origins }: { origins: string[] }) => !origins.includes("https://*.printables.com/*"),
    );
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "3DBenchy",
        url: "https://printables.com/model/3161-3d-benchy/files",
      },
    ]);
    const metadata = {
      data: {
        print: {
          id: "3161",
          name: "3DBenchy",
          license: { name: "CC BY-NC 4.0" },
          stls: [{ id: "stl-1", name: "benchy.stl", fileSize: 4 }],
          gcodes: [{ id: "gcode-1", name: "benchy.gcode", fileSize: 4 }],
        },
      },
    };
    const fetchImpl = vi.fn(async (url: string, _options: RequestInit = {}) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      if (url === "https://api.printables.com/graphql/") return response(metadata);
      throw new Error(`Unexpected Printables request: ${url}`);
    });
    vi.stubGlobal("fetch", fetchImpl);
    fakeBrowser.scripting.executeScript = vi
      .fn()
      .mockResolvedValueOnce([{ result: null }])
      .mockResolvedValueOnce([{ result: { pageTitle: "3DBenchy", jsonLd: [] } }])
      .mockRejectedValueOnce(new TypeError("Failed to fetch"));

    await import("../popup.ts");
    await settle();
    button("#capture").click();
    for (let attempt = 0; attempt < 6; attempt += 1) await settle();

    expect(element("#candidate-panel").hidden).toBe(false);
    expect(document.querySelectorAll("#candidate-list input")).toHaveLength(2);
    expect(fakeBrowser.permissions.request).toHaveBeenCalledWith({
      origins: ["https://*.printables.com/*"],
    });
    const metadataCall = fetchImpl.mock.calls.find(
      ([url]) => url === "https://api.printables.com/graphql/",
    );
    if (!metadataCall?.[1]) throw new Error("Missing Printables metadata request");
    expect(metadataCall[1].credentials).toBe("omit");
    expect(metadataCall[1].headers).not.toHaveProperty("Authorization");
    expect(JSON.stringify(metadataCall[1])).not.toContain("psk_vault_secret");
    const metadataExecutes = vi
      .mocked(fakeBrowser.scripting.executeScript)
      .mock.calls.filter(
        ([details]) =>
          Array.isArray(details.args) &&
          details.args[0] !== null &&
          typeof details.args[0] === "object" &&
          "query" in details.args[0],
      );
    expect(metadataExecutes).toHaveLength(0);
    expect(
      vi
        .mocked(fakeBrowser.scripting.executeScript)
        .mock.calls.some(
          ([details]) =>
            Array.isArray(details.args) &&
            details.args[0] !== null &&
            typeof details.args[0] === "object" &&
            "groups" in details.args[0],
        ),
    ).toBe(false);
  });

  it("asks for Printables access before page extraction or metadata fetch", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    const events: string[] = [];
    // The browser grants API, file and media hosts through one subdomain pattern.
    const granted = new Set<string>();
    fakeBrowser.permissions.contains = vi.fn(async ({ origins }: { origins: string[] }) =>
      origins.every((origin) => origin !== "https://*.printables.com/*" || granted.has(origin)),
    );
    fakeBrowser.permissions.request = vi.fn(async ({ origins }: { origins: string[] }) => {
      events.push(`request:${origins.join(" ")}`);
      origins.forEach((origin) => granted.add(origin));
      return true;
    });
    const fetchImpl = vi.fn(async (url: string) => {
      events.push(`fetch:${url}`);
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      if (url === "https://api.printables.com/graphql/")
        return response({
          data: {
            print: {
              id: "3161",
              name: "3DBenchy",
              license: { name: "CC BY-NC 4.0" },
              stls: [{ id: "stl-1", name: "benchy.stl", fileSize: 4 }],
            },
          },
        });
      throw new Error(`Unexpected request: ${url}`);
    });
    vi.stubGlobal("fetch", fetchImpl);
    fakeBrowser.scripting.executeScript = vi.fn(async () => {
      events.push("executeScript");
      return [{ frameId: 0, result: { pageTitle: "3DBenchy", jsonLd: [] } }];
    });

    await import("../popup.ts");
    await settle();
    events.length = 0;
    vi.mocked(fakeBrowser.scripting.executeScript).mockClear();
    fetchImpl.mockClear();
    button("#capture").click();
    for (let attempt = 0; attempt < 6; attempt += 1) await settle();

    const firstExecute = events.indexOf("executeScript");
    expect(firstExecute).toBeGreaterThanOrEqual(0);
    expect(events.slice(0, firstExecute)).toEqual(["request:https://*.printables.com/*"]);
    expect(element("#candidate-panel").hidden).toBe(false);
  });

  it("falls directly to manual Printables attachment when API permission is denied", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    fakeBrowser.permissions.contains = vi.fn(
      async ({ origins }: { origins: string[] }) => !origins.includes("https://*.printables.com/*"),
    );
    fakeBrowser.permissions.request = vi.fn().mockResolvedValue(false);
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      throw new Error(`Unexpected request: ${url}`);
    });
    vi.stubGlobal("fetch", fetchImpl);
    fakeBrowser.scripting.executeScript = vi.fn();

    await import("../popup.ts");
    await settle();
    vi.mocked(fakeBrowser.scripting.executeScript).mockClear();
    fetchImpl.mockClear();
    button("#capture").click();
    for (let attempt = 0; attempt < 6; attempt += 1) await settle();

    expect(element("#manual-file-panel").hidden).toBe(false);
    expect(fakeBrowser.scripting.executeScript).not.toHaveBeenCalled();
    expect(
      fetchImpl.mock.calls.some(([url]) => url === "https://api.printables.com/graphql/"),
    ).toBe(false);
  });

  it("fetches MakerWorld metadata through the MAIN seam with four unchecked live candidates", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "Calibration cube",
        url: "https://makerworld.com/en/models/1234-calibration-cube",
      },
    ]);
    const fetchImpl = vi.fn(async (url: string, _options: RequestInit = {}) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      if (url.includes("design-service/design")) {
        throw new Error(`Unexpected extension-context MakerWorld metadata request: ${url}`);
      }
      throw new Error(`Unexpected MakerWorld request: ${url}`);
    });
    vi.stubGlobal("fetch", fetchImpl);
    fakeBrowser.scripting.executeScript = vi
      .fn()
      .mockResolvedValueOnce([{ result: null }])
      .mockResolvedValueOnce([{ result: { pageTitle: "Calibration cube", jsonLd: [] } }])
      .mockResolvedValueOnce([
        {
          result: {
            ok: true,
            metadata: {
              fixtureVersion: "makerworld-design-service-v1",
              sourceItemId: "1234",
              source: { title: "Calibration cube", creatorName: "Maker" },
              files: [
                {
                  id: "instance-default",
                  filename: "cube—高.3mf",
                  fileType: "other",
                  sizeBytes: 4,
                },
                { id: "instance-alt", filename: "cube-alt.3mf", fileType: "other", sizeBytes: 4 },
                {
                  id: "instance-third",
                  filename: "cube-third.3mf",
                  fileType: "other",
                  sizeBytes: 4,
                },
                {
                  id: "instance-fourth",
                  filename: "cube-fourth.3mf",
                  fileType: "other",
                  sizeBytes: 4,
                },
              ],
            },
          },
        },
      ]);

    await import("../popup.ts");
    await settle();
    button("#capture").click();
    for (let attempt = 0; attempt < 6; attempt += 1) await settle();

    expect(element("#candidate-panel").hidden).toBe(false);
    expect(document.querySelectorAll("#candidate-list input")).toHaveLength(4);
    expect(
      [...document.querySelectorAll<HTMLInputElement>("#candidate-list input")].every(
        (input) => !input.checked,
      ),
    ).toBe(true);
    const metadataExecutes = vi
      .mocked(fakeBrowser.scripting.executeScript)
      .mock.calls.filter(
        ([details]) =>
          Array.isArray(details.args) &&
          details.args[0] !== null &&
          typeof details.args[0] === "object" &&
          "endpoint" in details.args[0] &&
          String(details.args[0].endpoint).includes("design-service/design"),
      );
    expect(metadataExecutes).toHaveLength(1);
    expect(metadataExecutes[0]?.[0].args?.[0]).toMatchObject({
      sourceItemId: "1234",
      fixtureVersion: "makerworld-design-service-v1",
    });
    expect(fetchImpl.mock.calls.some(([url]) => url.includes("design-service/design"))).toBe(false);
    expect(fakeBrowser.permissions.request).not.toHaveBeenCalledWith({
      origins: ["https://makerworld.com/*"],
    });
    expect(
      vi
        .mocked(fakeBrowser.scripting.executeScript)
        .mock.calls.some(
          ([details]) =>
            Array.isArray(details.args) &&
            details.args[0] !== null &&
            typeof details.args[0] === "object" &&
            "selectedIds" in details.args[0],
        ),
    ).toBe(false);
  });

  async function inFileWindow(input: string, verify: () => Promise<void>) {
    fakeBrowser.windows.create = vi.fn().mockResolvedValue({ id: 7 }) as never;
    vi.spyOn(window, "close").mockImplementation(() => {});
    requiredElement(input, HTMLInputElement).dispatchEvent(
      new MouseEvent("click", { cancelable: true }),
    );
    await vi.waitFor(() => expect(fakeBrowser.windows.create).toHaveBeenCalled());
    const handoff = await fakeBrowser.storage.session.get("printstash.detached-capture:v1");
    expect(JSON.stringify(handoff)).not.toContain("media.printables.com");
    expect(JSON.stringify(handoff)).not.toContain("boat-19.stl");
    const [tab] = await fakeBrowser.tabs.query({});
    fakeBrowser.tabs.get = vi.fn().mockResolvedValue(tab);
    const previous = location.href;
    try {
      vi.resetModules();
      document.documentElement.innerHTML = popupHtml;
      history.replaceState(null, "", "/popup.html?tab=42");
      await import("../popup.ts");
      await verify();
    } finally {
      history.replaceState(null, "", previous);
    }
  }

  describe("several print profiles of one MakerWorld design", () => {
    const checkbox = (selector: string) => requiredElement(selector, HTMLInputElement);

    async function reviewedProfiles(plainFiles: string[] = []) {
      await fakeBrowser.storage.local.set(pairedDevice);
      fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
        {
          id: 42,
          title: "Clicker toy",
          url: "https://makerworld.com/en/models/2917888-clicker-toy",
        },
      ]);
      const sessions: Record<string, unknown>[] = [];
      vi.stubGlobal("fetch", async (input: RequestInfo | URL, init: RequestInit = {}) => {
        const path = new URL(String(input)).pathname;
        if (path.endsWith("/health"))
          return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
        if (path.endsWith("/capture-capabilities"))
          return response({
            owner_user_id: 9,
            import_intent: true,
            resumable_slots: true,
            resumable_gallery: true,
            grouping: true,
          });
        if (path.endsWith("/capture-source-status")) return response([]);
        if (path.endsWith("/capture-sessions")) {
          sessions.push(JSON.parse(stringBody(init)));
          return response({ item: { id: 90, state: "completed" }, slots: [], recoverable: false });
        }
        if (path.endsWith("/capture-status"))
          return response({ state: "completed", completion: "complete", resulting_model_id: 91 });
        return response({}, 404);
      });
      const files = ["Keycaps", "Clicker base"].map((name, index) => ({
        id: `profile-${index}`,
        filename: `${name}.3mf`,
        fileType: "other",
        profile: { id: `profile-${index}`, name, origin: "provider" },
      }));
      const listed = [
        ...files,
        ...plainFiles.map((filename) => ({ id: filename, filename, fileType: "other" })),
      ];
      fakeBrowser.scripting.executeScript = vi.fn(async ({ args }: { args?: unknown[] }) => {
        const [request] = args ?? [];
        if (typeof request !== "object" || request === null)
          return [{ result: { pageTitle: "Clicker toy", jsonLd: [] } }];
        if ("selectedIds" in request && Array.isArray(request.selectedIds))
          return [
            {
              result: {
                ok: true,
                links: request.selectedIds.map((id: string) => ({
                  id,
                  url: `https://makerworld.bblmw.com/${id}.3mf`,
                })),
              },
            },
          ];
        return [
          {
            result: {
              ok: true,
              metadata: {
                fixtureVersion: "makerworld-design-service-v1",
                sourceItemId: "2917888",
                source: { title: "Clicker toy" },
                files: listed,
              },
            },
          },
        ];
      }) as never;
      await import("../popup.ts");
      await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
      button("#capture").click();
      await vi.waitFor(() =>
        expect(document.querySelectorAll("#candidate-list input")).toHaveLength(listed.length),
      );
      document
        .querySelectorAll<HTMLInputElement>("#candidate-list input")
        .forEach((input) => input.checked || input.click());
      return sessions;
    }

    async function importSelection() {
      if (!button("#page-done").hidden) button("#page-done").click();
      button("#capture").click();
      await vi.waitFor(() => expect(button("#open-inbox").hidden).toBe(false));
    }

    it.each([
      { they: "alternatives", hint: "Print profiles become options of the same part." },
      { they: "pieces", hint: "Each file becomes a part." },
    ])("become $they as the user says", async ({ they, hint }) => {
      const sessions = await reviewedProfiles();
      expect(checkbox("#profile-pieces").checked).toBe(false);
      if (they === "pieces") checkbox("#profile-pieces").click();
      expect(element("#grouping-hint").textContent).toBe(hint);

      await importSelection();

      expect(sessions).toMatchObject([{ grouping: they === "pieces" ? "parts" : "multipart" }]);
    });

    it.each([
      {
        they: "alternatives",
        hint: "Each file becomes a part. Print profiles become options of one part.",
      },
      { they: "pieces", hint: "Each file becomes a part." },
    ])("say what happens to them as $they beside a plain file", async ({ they, hint }) => {
      await reviewedProfiles(["Stand.stl"]);

      if (they === "pieces") checkbox("#profile-pieces").click();

      expect(element("#grouping-hint").textContent).toBe(hint);
    });

    it("are imported separately when the user stops grouping after calling them pieces", async () => {
      const sessions = await reviewedProfiles();
      checkbox("#profile-pieces").click();
      checkbox("#group-parts").click();

      await importSelection();

      expect(sessions).toMatchObject([{ grouping: "separate" }]);
    });

    it("stop being pieces when only one stays selected beside a plain file", async () => {
      const sessions = await reviewedProfiles(["Stand.stl"]);
      checkbox("#profile-pieces").click();
      document.querySelector<HTMLInputElement>("#candidate-list input")?.click();
      expect(element("#grouping-field").hidden).toBe(false);
      expect(element("#pieces-field").hidden).toBe(true);

      await importSelection();

      expect(sessions).toMatchObject([{ grouping: "multipart" }]);
    });

    it("are asked about again for the next design", async () => {
      await reviewedProfiles();
      checkbox("#profile-pieces").click();
      await importSelection();

      vi.resetModules();
      document.documentElement.innerHTML = popupHtml;
      await reviewedProfiles();

      expect(element("#pieces-field").hidden).toBe(false);
      expect(checkbox("#group-parts").checked).toBe(true);
      expect(checkbox("#profile-pieces").checked).toBe(false);
    });

    it("stay pieces when a file dialog needs a separate window", async () => {
      fakeBrowser.runtime.getPlatformInfo = vi.fn().mockResolvedValue({ os: "linux" }) as never;
      await reviewedProfiles();
      checkbox("#profile-pieces").click();

      await inFileWindow("#capture-cover", async () => {
        await vi.waitFor(() => expect(element("#file-count").textContent).toBe("2 of 2"));
        expect(element("#pieces-field").hidden).toBe(false);
        expect(checkbox("#profile-pieces").checked).toBe(true);
      });
    });

    it("are not asked about once they stay separate", async () => {
      await reviewedProfiles();
      expect(element("#pieces-field").hidden).toBe(false);

      checkbox("#group-parts").click();

      expect(element("#pieces-field").hidden).toBe(true);
    });

    it("are not asked about when only one is selected", async () => {
      await reviewedProfiles();

      document.querySelector<HTMLInputElement>("#candidate-list input")?.click();

      expect(element("#grouping-field").hidden).toBe(true);
    });
  });

  it("filters by print setting when filenames match", async () => {
    await fakeBrowser.storage.local.set({ vault: pairedVault, deviceCredential: "device-secret" });
    fakeBrowser.tabs.query = vi
      .fn()
      .mockResolvedValue([
        { id: 42, title: "Phone stand", url: "https://www.crealitycloud.com/model-detail/stand" },
      ]);
    vi.stubGlobal("fetch", async (input: RequestInfo | URL) =>
      String(input).endsWith("/health")
        ? response({ status: "ok", name: "PrintStash" })
        : response({}, 404),
    );
    const profiles = [
      ["Fine", "K2"],
      ["Fast", "Ender-3"],
    ].map(([name, printer], index) => {
      const id = String(index + 1).repeat(24);
      return {
        id,
        filename: "Phone stand.3mf",
        size: 1024,
        profile: { id, name, printer, origin: "provider" },
      };
    });
    fakeBrowser.scripting.executeScript = vi
      .fn()
      .mockResolvedValueOnce([{ result: null }])
      .mockResolvedValueOnce([{ result: { pageTitle: "Phone stand", jsonLd: [] } }])
      .mockResolvedValueOnce([
        { result: { ok: true, kind: "metadata", source: { title: "Phone stand" }, profiles } },
      ]);
    await import("../popup.ts");
    await settle();
    button("#capture").click();
    await vi.waitFor(() =>
      expect(document.querySelectorAll("#candidate-list input")).toHaveLength(2),
    );
    searchFiles("fast");
    const match = element("#candidate-list label:not([hidden])");
    expect(match.textContent).toContain("Fast");
    expect(match.textContent).toContain("Ender-3");
    searchFiles("k2");
    expect(element("#candidate-list label:not([hidden])").textContent).toContain("Fine");
    expect(element("#candidate-list").textContent).not.toContain("Fast");
  });

  it("requests MakerOnline download access before starting verification", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_test",
    });
    fakeBrowser.tabs.query = vi
      .fn()
      .mockResolvedValue([
        { id: 42, title: "Clip", url: "https://www.makeronline.com/en/model/Clip/100.html" },
      ]);
    vi.stubGlobal("fetch", async (url: string) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/login")) return response({ access_token: "test-token" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      return response({ status: "ok", name: "PrintStash" });
    });
    fakeBrowser.scripting.executeScript = vi
      .fn()
      .mockResolvedValueOnce([{ result: null }])
      .mockResolvedValueOnce([{ result: { pageTitle: "Clip", jsonLd: [] } }])
      .mockResolvedValueOnce([
        {
          result: {
            ok: true,
            kind: "metadata",
            source: { title: "Clip" },
            profiles: [
              {
                id: "200",
                filename: "clip.3mf",
                size: 1000,
                profile: { id: "200", name: "Fine", origin: "provider" },
              },
            ],
          },
        },
      ]);
    await import("../popup.ts");
    await settle();
    button("#capture").click();
    await vi.waitFor(() => expect(element("#candidate-panel").hidden).toBe(false));
    expect(requiredElement("#candidate-list input", HTMLInputElement).checked).toBe(true);
    fakeBrowser.permissions.contains = vi.fn().mockResolvedValue(false);
    fakeBrowser.permissions.request = vi.fn().mockResolvedValue(false);
    vi.mocked(fakeBrowser.scripting.executeScript).mockClear();

    button("#capture").click();
    await vi.waitFor(() =>
      expect(element("#status-message").textContent).toContain("Permission to download"),
    );

    expect(fakeBrowser.permissions.request).toHaveBeenCalledWith({
      origins: marketplaceAccessOrigins("makeronline"),
    });
    expect(marketplaceAccessOrigins("makeronline")).toContain(
      "https://acop-prod-private.s3-accelerate.amazonaws.com/*",
    );
    expect(fakeBrowser.scripting.executeScript).not.toHaveBeenCalled();
  });

  it("restores settings and checks the vault through fake storage and permission APIs", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    const fetchImpl = vi.fn(async (url) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      return response({ username: "owner", is_superuser: false });
    });
    vi.stubGlobal("fetch", fetchImpl);

    await import("../popup.ts");
    await settle();

    expect(fakeBrowser.permissions.contains).toHaveBeenCalledWith({
      origins: ["https://prints.example.com/*"],
    });
    expect(element("#connection-title").textContent).toBe("Connected");
    expect(button("#capture").disabled).toBe(false);
    expect(fetchImpl).toHaveBeenCalledTimes(3);
  });

  describe("connection lifecycle", () => {
    const previous = { vault: "https://vault-a.example.com", deviceCredential: "device-a" };
    const nextVault = "https://vault-b.example.com";

    async function openConnectionEditor() {
      await fakeBrowser.storage.local.set(previous);
      await import("../popup.ts");
      await settle();
      button("#edit-connection").click();
      requiredElement("#vault", HTMLInputElement).value = nextVault;
      requiredElement("#pairing-code", HTMLInputElement).value = "test-new-code";
    }

    it.each([200, 400])(
      "preserves the previous connection after cancelled verification: %s",
      async (status) => {
        const claim = deferred<Response>();
        let claimStarted = false;
        let requestSignal: AbortSignal | null | undefined;
        vi.stubGlobal(
          "fetch",
          vi.fn<typeof fetch>(async (url, options) => {
            if (String(url).endsWith("/claim")) {
              claimStarted = true;
              requestSignal = options?.signal;
              return claim.promise;
            }
            return response({ status: "ok", name: "PrintStash" });
          }),
        );
        await openConnectionEditor();
        button("#connect").click();
        await vi.waitFor(() => expect(claimStarted).toBe(true));
        expect(button("#cancel-edit").hidden).toBe(false);
        expect(button("#cancel-edit").disabled).toBe(false);
        button("#cancel-edit").click();
        claim.resolve(response({ credential: "device-b" }, status));
        await settle();
        expect(await fakeBrowser.storage.local.get()).toEqual(previous);
        expect(element("#connection-detail").textContent).toContain("vault-a.example.com");
        expect(element("#connection-panel").hidden).toBe(true);
        expect(element("#status").hidden).toBe(true);
        expect(requestSignal?.aborted).toBe(true);
        expect(fakeBrowser.permissions.remove).not.toHaveBeenCalledWith({
          origins: ["https://vault-a.example.com/*"],
        });
        expect(fakeBrowser.permissions.remove).toHaveBeenCalledWith({
          origins: ["https://vault-b.example.com/*"],
        });
      },
    );

    it("stops a cancelled health check before sending credentials", async () => {
      const health = deferred<Response>();
      const requests: string[] = [];
      vi.stubGlobal(
        "fetch",
        vi.fn<typeof fetch>(async (url) => {
          requests.push(String(url));
          if (String(url).startsWith(nextVault)) return health.promise;
          return response({ status: "ok", name: "PrintStash" });
        }),
      );
      await openConnectionEditor();
      button("#connect").click();
      await settle();
      button("#cancel-edit").click();
      health.resolve(response({ status: "ok", name: "PrintStash", credential: "device-b" }));
      await settle();
      expect(requests.filter((url) => url.startsWith(nextVault))).toEqual([
        `${nextVault}/api/v1/health`,
      ]);
      expect(await fakeBrowser.storage.local.get()).toEqual(previous);
    });

    it("drops recent titles when pairing another account on the same server", async () => {
      vi.stubGlobal("fetch", async () =>
        response({ status: "ok", name: "PrintStash", credential: "device-b" }),
      );
      await openConnectionEditor();
      await fakeBrowser.storage.local.set({
        recentCaptures: [{ vault: previous.vault, itemId: 7, title: "Private model" }],
      });
      requiredElement("#vault", HTMLInputElement).value = previous.vault;
      const publish = vi.spyOn(fakeBrowser.storage.local, "set");
      button("#connect").click();
      await vi.waitFor(() =>
        expect(publish).toHaveBeenCalledWith(
          expect.objectContaining({ deviceCredential: "device-b", recentCaptures: [] }),
        ),
      );
    });

    it("keeps publication exclusive until storage settles", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn<typeof fetch>(async () =>
          response({ status: "ok", name: "PrintStash", credential: "device-b" }),
        ),
      );
      await openConnectionEditor();
      const publication = deferred<void>();
      const originalSet = fakeBrowser.storage.local.set.bind(fakeBrowser.storage.local);
      vi.spyOn(fakeBrowser.storage.local, "set").mockImplementation(async (values) => {
        await publication.promise;
        await originalSet(values);
      });
      button("#connect").click();
      await settle();
      expect(button("#cancel-edit").disabled).toBe(true);
      button("#cancel-edit").click();
      expect(element("#connection-title").textContent).toBe("Checking…");
      publication.resolve(undefined);
      await settle();
      expect(await fakeBrowser.storage.local.get()).toEqual({
        vault: nextVault,
        deviceCredential: "device-b",
        deviceName: "Browser",
        recentCaptures: [],
      });
      expect(element("#connection-detail").textContent).toContain("vault-b.example.com");
    });

    it("preserves the previous connection when publication fails", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn<typeof fetch>(async () =>
          response({ status: "ok", name: "PrintStash", credential: "device-b" }),
        ),
      );
      await openConnectionEditor();
      vi.spyOn(fakeBrowser.storage.local, "set").mockRejectedValue(
        new Error("Storage unavailable"),
      );
      button("#connect").click();
      await settle();
      expect(await fakeBrowser.storage.local.get()).toEqual(previous);
      expect(element("#connection-detail").textContent).toContain("vault-a.example.com");
      expect(element("#status").textContent).toContain("Connection was not updated.");
      expect(button("#cancel-edit").disabled).toBe(false);
      expect(button("#connect").disabled).toBe(false);
    });

    it("ignores a cancelled response body after headers arrive", async () => {
      let body: ReadableStreamDefaultController<Uint8Array> | undefined;
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          body = controller;
        },
      });
      let claimStarted = false;
      vi.stubGlobal(
        "fetch",
        vi.fn<typeof fetch>(async (url) => {
          if (String(url).endsWith("/claim")) {
            claimStarted = true;
            return new Response(stream, { headers: { "Content-Type": "application/json" } });
          }
          return response({ status: "ok", name: "PrintStash" });
        }),
      );
      await openConnectionEditor();
      button("#connect").click();
      await vi.waitFor(() => expect(claimStarted).toBe(true));
      button("#cancel-edit").click();
      body?.enqueue(new TextEncoder().encode(JSON.stringify({ credential: "device-b" })));
      body?.close();
      await settle();
      expect(await fakeBrowser.storage.local.get()).toEqual(previous);
      expect(element("#status").hidden).toBe(true);
      expect(element("#connection-detail").textContent).toContain("vault-a.example.com");
    });

    it("finishes cancelled permission cleanup before a same-origin retry", async () => {
      const permission = deferred<boolean>();
      const cleanup = deferred<boolean>();
      const grantedOrigins = new Set(["https://vault-a.example.com/*"]);
      fakeBrowser.permissions.request = vi.fn(async ({ origins }) => {
        await permission.promise;
        for (const origin of origins ?? []) grantedOrigins.add(origin);
        return true;
      });
      fakeBrowser.permissions.remove = vi.fn(async ({ origins }) => {
        await cleanup.promise;
        for (const origin of origins ?? []) grantedOrigins.delete(origin);
        return true;
      });
      const requests: string[] = [];
      vi.stubGlobal(
        "fetch",
        vi.fn<typeof fetch>(async (url) => {
          requests.push(String(url));
          return response({ status: "ok", name: "PrintStash", credential: "device-b" });
        }),
      );
      await openConnectionEditor();
      button("#connect").click();
      button("#cancel-edit").click();
      permission.resolve(true);
      await settle();
      expect(button("#edit-connection").disabled).toBe(true);
      expect(requests).toEqual([`${previous.vault}/api/v1/health`]);
      cleanup.resolve(true);
      await settle();
      expect(grantedOrigins).toEqual(new Set(["https://vault-a.example.com/*"]));
      button("#edit-connection").click();
      requiredElement("#vault", HTMLInputElement).value = nextVault;
      requiredElement("#pairing-code", HTMLInputElement).value = "test-retry-code";
      button("#connect").click();
      await settle();
      expect(grantedOrigins).toEqual(new Set(["https://vault-b.example.com/*"]));
      expect((await fakeBrowser.storage.local.get()).deviceCredential).toBe("device-b");
    });

    it.each(["pairing", "api-key"])(
      "replaces the previous credential kind in one publication: %s",
      async (kind) => {
        const oldCredential =
          kind === "pairing"
            ? { vault: previous.vault, username: "old-user", apiKey: "test-old-key" }
            : previous;
        await fakeBrowser.storage.local.set(oldCredential);
        vi.stubGlobal(
          "fetch",
          vi.fn<typeof fetch>(async (url) => {
            if (String(url).endsWith("/login")) return response({ access_token: "test-jwt" });
            if (String(url).endsWith("/me"))
              return response({ username: "test-user", is_superuser: false });
            return response({ status: "ok", name: "PrintStash", credential: "device-b" });
          }),
        );
        await import("../popup.ts");
        await settle();
        button("#edit-connection").click();
        requiredElement(
          `#${kind === "pairing" ? "pairing" : "api-key"}-method`,
          HTMLInputElement,
        ).click();
        requiredElement("#vault", HTMLInputElement).value = nextVault;
        requiredElement("#pairing-code", HTMLInputElement).value = "test-code";
        requiredElement("#username", HTMLInputElement).value = "test-user";
        requiredElement("#key", HTMLInputElement).value = "test-new-key";
        button("#connect").click();
        await settle();
        const expected =
          kind === "pairing"
            ? { vault: nextVault, deviceCredential: "device-b", deviceName: "Browser" }
            : { vault: nextVault, username: "test-user", apiKey: "test-new-key" };
        expect(await fakeBrowser.storage.local.get()).toEqual({ ...expected, recentCaptures: [] });
        vi.resetModules();
        UploadRequest.instances = [];
        vi.stubGlobal("XMLHttpRequest", UploadRequest);
        document.documentElement.innerHTML = popupHtml;
        await import("../popup.ts");
        await settle();
        expect(element("#connection-title").textContent).toBe("Connected");
        expect(element("#connection-detail").textContent).toContain("vault-b.example.com");
      },
    );

    it.each([
      { label: "denied permission", granted: false, status: 200 },
      { label: "rejected pairing", granted: true, status: 400 },
    ])(
      "preserves the previous connection after a failed update: $label",
      async ({ granted, status }) => {
        vi.stubGlobal(
          "fetch",
          vi.fn<typeof fetch>(async (url) =>
            String(url).endsWith("/claim")
              ? response({ detail: "invalid_code" }, status)
              : response({ status: "ok", name: "PrintStash" }),
          ),
        );
        await openConnectionEditor();
        fakeBrowser.permissions.request = vi.fn().mockResolvedValue(granted);
        button("#connect").click();
        await settle();
        expect(await fakeBrowser.storage.local.get()).toEqual(previous);
        expect(element("#connection-detail").textContent).toContain("vault-a.example.com");
        expect(
          granted ? element("#connection-feedback").textContent : element("#status").textContent,
        ).toContain(granted ? "pairing code is invalid" : "Connection was not updated.");
        expect(button("#connect").disabled).toBe(false);
        expect(button("#cancel-edit").disabled).toBe(false);
      },
    );

    it("locks setup while prepared setup is pending", async () => {
      const prepared = deferred<Awaited<ReturnType<typeof fakeBrowser.scripting.executeScript>>>();
      fakeBrowser.scripting.executeScript = vi.fn().mockReturnValue(prepared.promise);
      await import("../popup.ts");
      await settle();
      expect(button("#connect").disabled).toBe(true);
      prepared.resolve([{ frameId: 0, result: null }]);
      await settle();
      expect(button("#connect").disabled).toBe(false);
    });

    it("locks setup while initialization reads are pending", async () => {
      const settings = deferred<Record<string, never>>();
      vi.spyOn(fakeBrowser.storage.local, "get").mockReturnValue(settings.promise);
      await import("../popup.ts");
      expect(button("#connect").disabled).toBe(true);
      settings.resolve({});
      await settle();
      expect(button("#connect").disabled).toBe(false);
    });

    it("locks connection controls during disconnect", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn<typeof fetch>(async () => response({ status: "ok", name: "PrintStash" })),
      );
      await openConnectionEditor();
      const removal = deferred<void>();
      const originalRemove = fakeBrowser.storage.local.remove.bind(fakeBrowser.storage.local);
      vi.spyOn(fakeBrowser.storage.local, "remove").mockImplementation(async (keys) => {
        await removal.promise;
        await originalRemove(keys);
      });
      button("#disconnect").click();
      expect(button("#cancel-edit").disabled).toBe(true);
      expect(button("#connect").disabled).toBe(true);
      expect(button("#disconnect").disabled).toBe(true);
      removal.resolve(undefined);
      await settle();
      expect(await fakeBrowser.storage.local.get()).toEqual({ vault: previous.vault });
      expect(element("#connection-title").textContent).toBe("Not connected");
      expect(button("#connect").disabled).toBe(false);
    });

    it("keeps the previous connection when disconnect storage fails", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn<typeof fetch>(async () => response({ status: "ok", name: "PrintStash" })),
      );
      await openConnectionEditor();
      vi.spyOn(fakeBrowser.storage.local, "remove").mockRejectedValue(
        new Error("Storage unavailable"),
      );
      button("#disconnect").click();
      await settle();
      expect(await fakeBrowser.storage.local.get()).toEqual(previous);
      expect(element("#status").textContent).toContain(
        "Couldn't remove the stored browser credential.",
      );
      expect(button("#connect").disabled).toBe(false);
      expect(button("#cancel-edit").disabled).toBe(false);
      expect(button("#disconnect").disabled).toBe(false);
    });
  });

  it("opens the Imports settings section used for browser pairing", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      deviceCredential: "device-secret",
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => response({ status: "ok", name: "PrintStash" })),
    );

    await import("../popup.ts");
    await settle();
    button("#open-api-settings").click();

    expect(fakeBrowser.tabs.create).toHaveBeenCalledWith({
      url: "https://prints.example.com/settings?section=imports",
    });
  });

  it("restores a paired device credential and clears it on disconnect", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      deviceCredential: "device-secret",
    });
    const fetchImpl = vi.fn(async (url) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      return response({}, 404);
    });
    vi.stubGlobal("fetch", fetchImpl);
    await import("../popup.ts");
    for (let attempt = 0; attempt < 4; attempt += 1) await settle();
    const stored = await fakeBrowser.storage.local.get([
      "vault",
      "deviceCredential",
      "username",
      "apiKey",
    ]);
    expect(stored).toMatchObject({
      vault: "https://prints.example.com",
      deviceCredential: "device-secret",
    });
    expect(stored.username).toBeUndefined();
    expect(stored.apiKey).toBeUndefined();
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    button("#edit-connection").click();
    button("#disconnect").click();
    await settle();
    expect(await fakeBrowser.storage.local.get("deviceCredential")).toEqual({});
    expect(fakeBrowser.permissions.remove).toHaveBeenCalledWith({
      origins: ["https://prints.example.com/*"],
    });
  });

  describe("disconnect host permissions", () => {
    async function connectSavedDevice(vault: string) {
      await fakeBrowser.storage.local.set({ vault, deviceCredential: "device-secret" });
      vi.stubGlobal(
        "fetch",
        vi.fn<typeof fetch>(async () => response({ status: "ok", name: "PrintStash" })),
      );
      await import("../popup.ts");
      await vi.waitFor(() => expect(element("#connection-title").textContent).toBe("Connected"));
      vi.mocked(fakeBrowser.permissions.contains).mockClear();
      button("#edit-connection").click();
    }

    it.each([
      { vault: "http://192.168.1.20:8000", origin: "http://192.168.1.20/*" },
      { vault: "http://prints.local:8000", origin: "http://prints.local/*" },
      { vault: "http://printstash:8000", origin: "http://printstash/*" },
      { vault: "http://vault.localhost:8000", origin: "http://vault.localhost/*" },
      { vault: "http://[fd00::1]:8000", origin: "http://[fd00::1]/*" },
      { vault: "http://127.0.0.2:8000", origin: "http://127.0.0.2/*" },
      { vault: "https://localhost:8443", origin: "https://localhost/*" },
      { vault: "https://127.0.0.1:8443", origin: "https://127.0.0.1/*" },
      { vault: "https://[::1]:8443", origin: "https://[::1]/*" },
    ])("removes optional local vault access on disconnect: $vault", async ({ vault, origin }) => {
      await connectSavedDevice(vault);
      vi.mocked(fakeBrowser.permissions.contains).mockResolvedValue(false);

      button("#disconnect").click();
      await vi.waitFor(() =>
        expect(element("#connection-title").textContent).toBe("Not connected"),
      );

      expect(await fakeBrowser.storage.local.get()).toEqual({ vault });
      expect(fakeBrowser.permissions.remove).toHaveBeenCalledExactlyOnceWith({ origins: [origin] });
      expect(fakeBrowser.permissions.contains).toHaveBeenCalledExactlyOnceWith({
        origins: [origin],
      });
      expect(element("#status-message").textContent).toBe(
        "Disconnected. The stored browser credential and server permission were removed from this browser.",
      );
    });

    it.each(["http://localhost:8000", "http://127.0.0.1:8000", "http://[::1]:8000"])(
      "explains retained built-in loopback access: %s",
      async (vault) => {
        await connectSavedDevice(vault);

        button("#disconnect").click();
        await vi.waitFor(() =>
          expect(element("#connection-title").textContent).toBe("Not connected"),
        );

        expect(await fakeBrowser.storage.local.get()).toEqual({ vault });
        expect(fakeBrowser.permissions.remove).not.toHaveBeenCalled();
        expect(fakeBrowser.permissions.contains).not.toHaveBeenCalled();
        expect(element("#status-message").textContent).toBe(
          "Disconnected. The stored browser credential was removed; built-in loopback access contains no credentials.",
        );
      },
    );

    it.each(["retained", "rejected"])(
      "explains an optional local permission that the browser retained: %s",
      async (outcome) => {
        const vault = "http://192.168.1.20:8000";
        await connectSavedDevice(vault);
        if (outcome === "rejected")
          vi.mocked(fakeBrowser.permissions.remove).mockRejectedValue(
            new Error("Permission removal failed"),
          );
        else vi.mocked(fakeBrowser.permissions.remove).mockResolvedValue(false);

        button("#disconnect").click();
        await vi.waitFor(() =>
          expect(element("#connection-title").textContent).toBe("Not connected"),
        );

        expect(await fakeBrowser.storage.local.get()).toEqual({ vault });
        expect(fakeBrowser.permissions.remove).toHaveBeenCalledExactlyOnceWith({
          origins: ["http://192.168.1.20/*"],
        });
        expect(element("#status-message").textContent).toBe(
          "Disconnected and removed the stored browser credential, but Chrome kept the server permission. Remove it from the extension's site access settings.",
        );
      },
    );
  });

  describe("capture authentication retirement", () => {
    const stages = ["slot_create", "slot_upload", "slot_finalize"] as const;
    const stored = { vault: "https://vault-a.example.com", deviceCredential: "test-credential-a" };

    async function startRichFailure(stage: (typeof stages)[number], status: number, hold = false) {
      await fakeBrowser.storage.local.set(stored);
      fakeBrowser.scripting.executeScript = vi
        .fn()
        .mockResolvedValue([{ frameId: 0, result: { pageTitle: "Part", jsonLd: [] } }]);
      const held = deferred<Response>();
      const requests: { url: string; method: string; authorization: string | null }[] = [];
      let rejectionEnabled = false;
      let rejectionReached = false;
      vi.stubGlobal(
        "fetch",
        vi.fn<typeof fetch>(async (input, options = {}) => {
          const url = String(input);
          requests.push({
            url,
            method: options.method ?? "GET",
            authorization: new Headers(options.headers).get("Authorization"),
          });
          if (url.endsWith("/capture-capabilities")) return response({}, 404);
          if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
          if (url.endsWith("/claim")) return response({ credential: "test-credential-b" });
          if (url.includes("api.printables.com")) return response({}, 503);
          if (options.method === "DELETE") return new Response(null, { status: 204 });
          const currentStage = url.endsWith("/capture-upload-slots")
            ? "slot_create"
            : options.method === "PUT"
              ? "slot_upload"
              : "slot_finalize";
          if (rejectionEnabled && currentStage === stage) {
            rejectionReached = true;
            return hold
              ? held.promise
              : response(
                  { detail: status === 401 ? "invalid_browser_credential" : "insufficient_scope" },
                  status,
                );
          }
          if (currentStage === "slot_create") {
            const body = JSON.parse(stringBody(options));
            return response({
              item: { id: 44 },
              slots: body.files.map(
                (file: {
                  id: string;
                  filename: string;
                  media_type: string;
                  size_bytes: number;
                  sha256: string;
                }) => ({ ...file, id: "slot-a", role: "file", source_file_id: file.id }),
              ),
            });
          }
          return currentStage === "slot_finalize"
            ? response({ id: 44, state: "review" })
            : new Response(null, { status: 204 });
        }),
      );
      await import("../popup.ts");
      await vi.waitFor(() => expect(element("#connection-title").textContent).toBe("Connected"));
      async function sendManualFile() {
        button("#capture").click();
        await vi.waitFor(() => expect(element("#manual-file-panel").hidden).toBe(false));
        const input = requiredElement("#manual-file", HTMLInputElement);
        const file = new File(["mesh"], "part.stl", { type: "model/stl" });
        Object.defineProperty(input, "files", {
          configurable: true,
          value: { 0: file, length: 1, item: (index: number) => (index === 0 ? file : null) },
        });
        button("#capture").click();
      }
      await sendManualFile();
      await vi.waitFor(() =>
        expect(element("#status").textContent).toContain("Sent to Pending Imports"),
      );
      expect(button("#open-inbox").hidden).toBe(false);
      rejectionEnabled = true;
      button("#edit-connection").click();
      button("#cancel-edit").click();
      await sendManualFile();
      await vi.waitFor(() => expect(rejectionReached).toBe(true));
      return { held, requests };
    }

    it.each(stages)(
      "retires the connection after rich capture authentication failure: %s",
      async (stage) => {
        await startRichFailure(stage, 401);
        await settle();
        expect(element("#connection-title").textContent).toBe("Connection problem");
        expect(element("#connection-detail").textContent).toBe(
          "Reconnect PrintStash to continue importing.",
        );
        expect(element("#connection-panel").hidden).toBe(false);
        expect(button("#capture").disabled).toBe(true);
        expect(button("#open-inbox").hidden).toBe(true);
        expect(element("#manual-file-panel").hidden).toBe(true);
        expect(element("#candidate-panel").hidden).toBe(true);
        expect(await fakeBrowser.storage.local.get()).toEqual({
          ...stored,
          recentCaptures: expect.any(Array),
        });
      },
    );

    it.each(stages)(
      "keeps the connection after rich capture permission failure: %s",
      async (stage) => {
        await startRichFailure(stage, 403);
        await settle();
        expect(element("#connection-title").textContent).toBe("Connected");
        expect(element("#status").textContent).toContain("insufficient_scope");
        expect(button("#capture").disabled).toBe(false);
        expect(element("#manual-file-panel").hidden).toBe(false);
        expect(await fakeBrowser.storage.local.get()).toEqual({
          ...stored,
          recentCaptures: expect.any(Array),
        });
      },
    );

    it("ignores retired rich authentication failures", async () => {
      const { held, requests } = await startRichFailure("slot_upload", 401, true);
      button("#edit-connection").click();
      requiredElement("#vault", HTMLInputElement).value = "https://vault-b.example.com";
      requiredElement("#pairing-code", HTMLInputElement).value = "test-code-b";
      button("#connect").click();
      await vi.waitFor(() =>
        expect(element("#connection-detail").textContent).toContain("vault-b.example.com"),
      );
      held.resolve(response({ detail: "invalid_browser_credential" }, 401));
      await settle();
      expect(element("#connection-title").textContent).toBe("Connected");
      expect(element("#status").textContent).toContain("Connection verified");
      expect(
        requests.filter(
          (request) =>
            request.url.startsWith("https://vault-b.example.com") && request.authorization !== null,
        ),
      ).toEqual([]);
      expect((await fakeBrowser.storage.local.get()).deviceCredential).toBe("test-credential-b");
    });

    it("retires the connection after direct capture authentication failure", async () => {
      await fakeBrowser.storage.local.set(stored);
      fakeBrowser.tabs.query = vi
        .fn()
        .mockResolvedValue([{ id: 42, title: "Part", url: "https://models.example.com/part.stl" }]);
      vi.stubGlobal(
        "fetch",
        vi.fn<typeof fetch>(async (url) =>
          String(url).endsWith("/health")
            ? response({ status: "ok", name: "PrintStash" })
            : response({ detail: "invalid_browser_credential" }, 401),
        ),
      );
      await import("../popup.ts");
      await settle();
      button("#capture").click();
      await settle();
      expect(element("#connection-title").textContent).toBe("Connection problem");
      expect(element("#connection-detail").textContent).toBe(
        "Reconnect PrintStash to continue importing.",
      );
      expect(button("#capture").disabled).toBe(true);
      expect(await fakeBrowser.storage.local.get()).toEqual(stored);
    });
  });

  it("falls back to a local Printables file without metadata-only capture", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    const fetchImpl = vi.fn(async (url, options: RequestInit = {}) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      if (url.endsWith("/capture-upload-slots")) {
        const body = JSON.parse(stringBody(options));
        return response(
          {
            item: { id: 22 },
            slots: [
              {
                id: "slot-printables-manual",
                role: "file",
                source_file_id: "3161:benchy.3mf",
                filename: "benchy.3mf",
                media_type: "model/3mf",
                size_bytes: 4,
                sha256: body.files[0].sha256,
              },
            ],
          },
          201,
        );
      }
      if (url.endsWith("/capture-upload-slots/slot-printables-manual"))
        return new Response(null, { status: 204 });
      if (url.endsWith("/capture-upload-finalize")) return response({ id: 22, state: "review" });
      throw new Error(`Unexpected metadata-only capture: ${url}`);
    });
    vi.stubGlobal("fetch", fetchImpl);
    fakeBrowser.scripting.executeScript = vi.fn().mockResolvedValue([
      {
        result: {
          pageTitle: "3DBenchy",
          jsonLd: [
            JSON.stringify({
              name: "3DBenchy",
              image: "data:image/png;base64,secret",
              contentUrl: "https://media.printables.com/files/benchy.3mf?signature=signed-secret",
            }),
          ],
        },
      },
    ]);

    await import("../popup.ts");
    await settle();
    button("#capture").click();
    for (let attempt = 0; attempt < 4; attempt += 1) await settle();

    expect(element("#manual-file-panel").hidden).toBe(false);
    expect(element("#status").textContent).toContain(
      "Download the file from Printables, then attach it here.",
    );
    expect(fetchImpl.mock.calls.some(([url]) => url.endsWith("/api/v1/inbox"))).toBe(false);

    const input = requiredElement("#manual-file", HTMLInputElement);
    const file = new File(["mesh"], "benchy.3mf", { type: "model/3mf" });
    Object.defineProperty(input, "files", {
      configurable: true,
      value: { 0: file, length: 1, item: (index: number) => (index === 0 ? file : null) },
    });
    button("#capture").click();
    for (let attempt = 0; attempt < 10; attempt += 1) await settle();

    const createCall = fetchImpl.mock.calls.find(([url]) => url.endsWith("/capture-upload-slots"));
    if (createCall === undefined || createCall[1] === undefined)
      throw new Error("Missing durable slot creation request");
    const createBody = stringBody(createCall[1]);
    expect(JSON.parse(createBody)).toMatchObject({
      capture_source: {
        provider: "printables",
        canonical_url: "https://www.printables.com/model/3161-3d-benchy/files",
        source_item_id: "3161",
        fields: { title: { value: "3DBenchy", origin: "confirmed" } },
      },
      files: [
        {
          id: "3161:benchy.3mf",
          filename: "benchy.3mf",
          size_bytes: 4,
          sha256: expect.stringMatching(/^[a-f0-9]{64}$/),
        },
      ],
    });
    expect(createBody).not.toContain("psk_vault_secret");
    expect(createBody).not.toContain("vault-jwt");
    expect(createBody).not.toContain("base64");
    expect(createBody).not.toContain("signed-secret");
    expect(fetchImpl.mock.calls.map(([url]) => url)).toEqual([
      "https://prints.example.com/api/v1/health",
      "https://prints.example.com/api/v1/auth/login",
      "https://prints.example.com/api/v1/auth/me",
      "https://api.printables.com/graphql/",
      "https://prints.example.com/api/v1/inbox/capture-upload-slots",
      "https://prints.example.com/api/v1/inbox/capture-upload-slots/slot-printables-manual",
      "https://prints.example.com/api/v1/inbox/22/capture-upload-finalize",
    ]);
    expect(element("#status").textContent).toContain("Sent to Pending Imports");
  });

  it("fails closed to a local Printables file when capture acquisition is unusable", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      if (url.endsWith("/inbox")) return response({ detail: "user_file_required" }, 400);
      throw new Error(`Unexpected request: ${url}`);
    });
    vi.stubGlobal("fetch", fetchImpl);
    fakeBrowser.scripting.executeScript = vi
      .fn()
      .mockResolvedValueOnce([{ result: null }])
      .mockResolvedValueOnce([{ result: { pageTitle: "3DBenchy", jsonLd: "not-an-array" } }]);

    await import("../popup.ts");
    await settle();
    button("#capture").click();
    for (let attempt = 0; attempt < 4; attempt += 1) await settle();

    expect(element("#manual-file-panel").hidden).toBe(false);
    expect(element("#status").textContent).toContain(
      "Download the file from Printables, then attach it here.",
    );
    expect(fetchImpl.mock.calls.some(([url]) => url.endsWith("/api/v1/inbox"))).toBe(false);
  });

  it("bounds JSON-LD scripts before returning page metadata to the popup", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/capture-capabilities")) return response({}, 404);
        if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
        if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
        if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
        return response({ id: 22, state: "captured" }, 202);
      }),
    );
    fakeBrowser.scripting.executeScript = vi
      .fn()
      .mockResolvedValue([{ result: { pageTitle: "3DBenchy", jsonLd: [] } }]);
    await import("../popup.ts");
    for (let attempt = 0; attempt < 4; attempt += 1) await settle();
    button("#capture").click();
    for (let attempt = 0; attempt < 4; attempt += 1) await settle();

    const executeScript = vi.mocked(fakeBrowser.scripting.executeScript);
    const invocation = executeScript.mock.calls.find(([details]) => {
      const args = details.args;
      return (
        Array.isArray(args) &&
        typeof args[0] === "object" &&
        args[0] !== null &&
        "maxScripts" in args[0] &&
        "maxScriptBytes" in args[0] &&
        "maxTotalBytes" in args[0]
      );
    });
    const details = invocation?.[0];
    if (!details?.func || !details.args?.[0]) throw new Error("Missing JSON-LD collection script");
    const collect = details.func as (limits: {
      maxScripts: number;
      maxScriptBytes: number;
      maxTotalBytes: number;
    }) => { jsonLd: string[] };
    const limits = details.args[0] as {
      maxScripts: number;
      maxScriptBytes: number;
      maxTotalBytes: number;
    };
    const appendJsonLd = (count: number, text: string) => {
      for (let index = 0; index < count; index += 1) {
        const script = document.createElement("script");
        script.type = "application/ld+json";
        script.textContent = text;
        document.body.append(script);
      }
    };
    const clearJsonLd = () => {
      document.querySelectorAll('script[type="application/ld+json"]').forEach((script) => {
        script.remove();
      });
    };

    appendJsonLd(limits.maxScripts + 1, '{"name":"hostile"}');
    expect(collect(limits).jsonLd).toEqual([]);
    clearJsonLd();

    const aggregateText = "x".repeat(Math.floor(limits.maxTotalBytes / limits.maxScripts) + 1);
    appendJsonLd(limits.maxScripts, aggregateText);
    expect(aggregateText.length).toBeLessThan(limits.maxScriptBytes);
    expect(collect(limits).jsonLd).toEqual([]);
    clearJsonLd();

    appendJsonLd(1, "x".repeat(limits.maxScriptBytes + 1));
    expect(collect(limits).jsonLd).toEqual([]);
  });

  it("requires Printables file confirmation before using durable upload slots", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    fakeBrowser.scripting.executeScript = printablesTab();
    const fetchImpl = vi.fn(async (url: string, options: RequestInit = {}) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      if (url === "https://api.printables.com/graphql/") {
        const requestBody = JSON.parse(stringBody(options));
        if (requestBody.query.includes("mutation")) {
          return response({
            data: {
              getDownloadLink: {
                ok: true,
                output: {
                  files: [
                    {
                      id: "file-3mf",
                      link: "https://media.printables.com/files/benchy.3mf?signature=signed-secret",
                    },
                  ],
                },
              },
            },
          });
        }
        return response({
          data: {
            print: {
              id: "3161",
              images: [],
              name: "3DBenchy",
              description:
                "<p>Live <strong>description</strong></p><p>Second paragraph</p><script>document.cookie = 'session-cookie'</script>",
              summary: "Fallback summary",
              datePublished: "2026-08-20T10:20:30Z",
              modified: "2026-08-21T11:22:33Z",
              user: { id: "ada-7", publicUsername: "Ada Maker", handle: "ada-maker" },
              tags: [{ name: " Calibration " }, { name: "boat" }, { name: "boat" }],
              contentUrl: "https://media.printables.com/files/secret.3mf?signature=signed-secret",
              sessionCookie: "session-cookie",
              license: { name: "CC BY-NC 4.0" },
              otherFiles: [{ id: "file-3mf", name: "benchy.3mf", fileSize: 4 }],
              stls: [{ id: "file-stl", name: "benchy.stl", fileSize: 4 }],
            },
          },
        });
      }
      if (url.startsWith("https://media.printables.com/")) {
        return new Response("mesh", {
          status: 200,
          headers: { "Content-Type": "model/3mf" },
        });
      }
      if (url.endsWith("/capture-upload-slots")) {
        const body = typeof options.body === "string" ? JSON.parse(options.body) : null;
        return response(
          {
            item: { id: 51 },
            slots: [
              {
                id: "slot-printables",
                role: "file",
                source_file_id: "file-3mf",
                filename: "benchy.3mf",
                media_type: "model/3mf",
                size_bytes: 4,
                sha256: body.files[0].sha256,
              },
            ],
          },
          201,
        );
      }
      if (url.endsWith("/capture-upload-slots/slot-printables")) {
        return new Response(null, { status: 204 });
      }
      if (url.endsWith("/capture-upload-finalize")) return response({ id: 51, state: "ready" });
      throw new Error(`Unexpected request: ${url}`);
    });
    vi.stubGlobal("fetch", fetchImpl);

    await import("../popup.ts");
    await settle();
    button("#capture").click();
    for (let attempt = 0; attempt < 4; attempt += 1) await settle();

    expect(element("#candidate-panel").hidden).toBe(false);
    expect(element("#candidate-panel legend").textContent).toBe("Select Printables files");
    expect(button("#capture").textContent).toBe("Confirm and upload selected files");
    expect(fetchImpl.mock.calls.some(([url]) => url.includes("/api/v1/inbox"))).toBe(false);
    expect(
      fetchImpl.mock.calls.filter(([url]) => url === "https://api.printables.com/graphql/"),
    ).toHaveLength(1);
    expect(
      vi.mocked(fakeBrowser.scripting.executeScript).mock.calls.filter(([details]) => {
        const args = details.args;
        return (
          Array.isArray(args) &&
          args[0] !== null &&
          typeof args[0] === "object" &&
          "groups" in args[0]
        );
      }),
    ).toHaveLength(0);
    const candidates = document.querySelectorAll<HTMLInputElement>("#candidate-list input");
    expect(candidates).toHaveLength(2);
    candidates[0]?.click();

    button("#capture").click();
    for (let attempt = 0; attempt < 10; attempt += 1) await settle();

    expect(
      fetchImpl.mock.calls.filter(([url]) => url.startsWith("https://media.printables.com/")),
    ).toHaveLength(1);
    const linkCalls = fetchImpl.mock.calls.filter(
      ([url]) => url === "https://api.printables.com/graphql/",
    );
    expect(linkCalls).toHaveLength(2);
    const linkCall = linkCalls[1];
    if (!linkCall?.[1]) throw new Error("Missing Printables link request");
    // Links come from the tab, with the visitor's Printables session (#767).
    expect(linkCall[1].credentials).toBe("include");
    expect(linkCall[1].headers).not.toHaveProperty("Authorization");
    expect(JSON.parse(stringBody(linkCall[1]))).toMatchObject({
      variables: { files: [{ fileType: "other", ids: ["file-3mf"] }] },
    });
    expect(
      vi
        .mocked(fakeBrowser.scripting.executeScript)
        .mock.calls.some(
          ([details]) =>
            Array.isArray(details.args) &&
            details.args[0] !== null &&
            typeof details.args[0] === "object" &&
            "groups" in details.args[0],
        ),
    ).toBe(true);
    // Every link is resolved before PrintStash is asked to hold the import.
    const urls = fetchImpl.mock.calls.map(([url]) => url);
    expect(urls.lastIndexOf("https://api.printables.com/graphql/")).toBeLessThan(
      urls.findIndex((url) => url.endsWith("/capture-upload-slots")),
    );
    const createCall = fetchImpl.mock.calls.find(([url]) => url.endsWith("/capture-upload-slots"));
    if (createCall === undefined || createCall[1] === undefined) {
      throw new Error(
        `Missing durable slot creation request: ${fetchImpl.mock.calls.map(([url]) => url).join(", ")}; status=${element("#status").textContent}`,
      );
    }
    const createBody = stringBody(createCall[1]);
    expect(JSON.parse(createBody)).toMatchObject({
      capture_source: {
        provider: "printables",
        source_item_id: "3161",
        fields: {
          description: {
            value: "Live description\nSecond paragraph",
            origin: "confirmed",
          },
          creator_name: { value: "Ada Maker", origin: "confirmed" },
          creator_id: { value: "ada-7", origin: "confirmed" },
          creator_url: {
            value: "https://www.printables.com/@ada-maker",
            origin: "confirmed",
          },
          published_at: { value: "2026-08-20T10:20:30Z", origin: "confirmed" },
          updated_at: { value: "2026-08-21T11:22:33Z", origin: "confirmed" },
        },
        tags: ["calibration", "boat"],
      },
      files: [
        {
          id: "file-3mf",
          filename: "benchy.3mf",
          size_bytes: 4,
          sha256: expect.stringMatching(/^[a-f0-9]{64}$/),
        },
      ],
    });
    expect(createBody).not.toContain("signed-secret");
    expect(createBody).not.toContain("session-cookie");
    expect(createBody).not.toContain("document.cookie");
    expect(fetchImpl.mock.calls.some(([url]) => url.endsWith("/api/v1/inbox"))).toBe(false);
    expect(JSON.stringify(await fakeBrowser.storage.local.get())).not.toContain("signed-secret");
    expect(fetchImpl.mock.calls.some(([url]) => url.endsWith("/capture-upload-finalize"))).toBe(
      true,
    );
    expect(element("#status").textContent).toContain("Sent to Pending Imports");
    expect(element("#status").textContent).not.toContain("code:");
  });

  it.each([
    {
      name: "asks once at the click for every Printables host the download uses",
      alreadyGranted: false,
      grant: true,
    },
    { name: "uses an existing Printables host permission", alreadyGranted: true, grant: true },
    {
      name: "offers a downloaded file when Printables host permission is denied",
      alreadyGranted: false,
      grant: false,
    },
  ])("$name", async ({ alreadyGranted, grant }) => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    fakeBrowser.scripting.executeScript = printablesTab();
    // As in Chrome, the subdomain pattern also grants files.printables.com.
    let hostGranted = alreadyGranted;
    const printablesHost = (origin: string) => /^https:\/\/[^/]*printables\.com\/\*$/.test(origin);
    const hostRequests: string[][] = [];
    fakeBrowser.permissions.contains = vi.fn(
      async ({ origins }: { origins: string[] }) => hostGranted || !origins.some(printablesHost),
    );
    fakeBrowser.permissions.request = vi.fn(async ({ origins }: { origins: string[] }) => {
      hostRequests.push(origins.filter(printablesHost));
      hostGranted = grant;
      return grant;
    });
    const fetchImpl = vi.fn(async (url: string, options: RequestInit = {}) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      if (url === "https://api.printables.com/graphql/") {
        if (JSON.parse(stringBody(options)).query.includes("mutation")) {
          return response({
            data: {
              getDownloadLink: {
                ok: true,
                output: {
                  files: [
                    { id: "first", link: "https://files.printables.com/first.3mf?token=secret" },
                    { id: "second", link: "https://files.printables.com/second.3mf?token=secret" },
                  ].filter((file) =>
                    JSON.stringify(JSON.parse(stringBody(options)).variables.files).includes(
                      file.id,
                    ),
                  ),
                },
              },
            },
          });
        }
        return response({
          data: {
            print: {
              id: "3161",
              images: [],
              name: "3DBenchy",
              otherFiles: [
                { id: "first", name: "first.3mf", fileSize: 4 },
                { id: "second", name: "second.3mf", fileSize: 4 },
              ],
            },
          },
        });
      }
      if (url.startsWith("https://files.printables.com/")) {
        return new Response("mesh", { status: 200, headers: { "Content-Type": "model/3mf" } });
      }
      if (url.endsWith("/capture-upload-slots")) {
        const files = JSON.parse(stringBody(options)).files as {
          id: string;
          filename: string;
          size_bytes: number;
          sha256: string;
        }[];
        return response(
          {
            item: { id: 51 },
            slots: files.map((file, index) => ({
              id: `slot-${index}`,
              role: "file",
              source_file_id: file.id,
              filename: file.filename,
              media_type: "model/3mf",
              size_bytes: file.size_bytes,
              sha256: file.sha256,
            })),
          },
          201,
        );
      }
      if (url.includes("/capture-upload-slots/slot-")) return new Response(null, { status: 204 });
      if (url.endsWith("/capture-upload-finalize")) return response({ id: 51, state: "ready" });
      throw new Error(`Unexpected request: ${url}`);
    });
    vi.stubGlobal("fetch", fetchImpl);

    await import("../popup.ts");
    await settle();
    vi.mocked(fakeBrowser.permissions.request).mockClear();
    hostRequests.length = 0;
    button("#capture").click();
    for (let attempt = 0; attempt < 4; attempt += 1) await settle();

    expect(hostRequests).toEqual(
      alreadyGranted ? [] : [expect.arrayContaining(["https://*.printables.com/*"])],
    );
    if (!grant) {
      expect(element("#status").textContent).toContain("Permission to download");
      expect(element("#manual-file-panel").hidden).toBe(false);
      expect(
        fetchImpl.mock.calls.some(([url]) => url.startsWith("https://api.printables.com/")),
      ).toBe(false);
      expect(fetchImpl.mock.calls.some(([url]) => url.includes("/api/v1/inbox"))).toBe(false);
      return;
    }
    expect(document.querySelectorAll("#candidate-list input")).toHaveLength(2);
    button("#capture").click();
    for (let attempt = 0; attempt < 12; attempt += 1) await settle();

    // No second prompt mid-transfer: it could close the toolbar popup.
    expect(hostRequests).toHaveLength(alreadyGranted ? 0 : 1);
    expect(element("#status").textContent).toContain("Sent to Pending Imports");
  });

  it.each([
    { connection: "paired device", status: 401 },
    { connection: "signed-in account", status: 422 },
  ])("sends selected MakerWorld files to v0.15.1 with a $connection", async ({ status }) => {
    await fakeBrowser.storage.local.set(
      status === 401
        ? pairedDevice
        : { vault: pairedDevice.vault, username: "owner", apiKey: "psk_vault_secret" },
    );
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "Calibration cube",
        url: "https://makerworld.com/en/models/1234-calibration-cube",
      },
    ]);
    fakeBrowser.scripting.executeScript = vi
      .fn()
      .mockResolvedValueOnce([{ result: null }])
      .mockResolvedValueOnce([{ result: { pageTitle: "Calibration cube", jsonLd: [] } }])
      .mockResolvedValueOnce([
        {
          result: {
            ok: true,
            metadata: {
              fixtureVersion: "makerworld-design-service-v1",
              sourceItemId: "1234",
              source: { title: "Calibration cube", creatorName: "Maker" },
              files: [
                {
                  id: "instance-default",
                  filename: "cube—高.3mf",
                  fileType: "other",
                  sizeBytes: 4,
                },
                { id: "instance-alt", filename: "cube-alt.3mf", fileType: "other", sizeBytes: 4 },
                {
                  id: "instance-third",
                  filename: "cube-third.3mf",
                  fileType: "other",
                  sizeBytes: 4,
                },
                {
                  id: "instance-fourth",
                  filename: "cube-fourth.3mf",
                  fileType: "other",
                  sizeBytes: 4,
                },
              ],
            },
          },
        },
      ])
      .mockImplementation(async ({ args }) =>
        args?.[0] === "makerworld"
          ? [{ result: ["https://makerworld.bblmw.com/cover.png"] }]
          : [
              {
                result: {
                  ok: true,
                  links: [
                    {
                      id: "instance-alt",
                      url: "https://makerworld.bblmw.com/files/cube-alt.3mf?signature=signed-secret",
                    },
                  ],
                },
              },
            ],
      );
    const fetchImpl = vi.fn(async (url: string, options: RequestInit = {}) => {
      if (url.endsWith("/capture-capabilities")) {
        return status === 401
          ? response({ detail: "not_authenticated" }, 401)
          : response(
              {
                detail: "request_validation_failed",
                errors: [
                  {
                    type: "int_parsing",
                    loc: ["path", "item_id"],
                    input: "capture-capabilities",
                  },
                ],
              },
              422,
            );
      }
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      if (url === "https://makerworld.com/api/v1/design-service/design/1234")
        return response({
          id: "1234",
          title: "Calibration cube",
          designCreator: "Maker",
          instances: [
            { id: "instance-default", title: "cube—高.3mf", fileSize: 4 },
            { id: "instance-alt", title: "cube-alt.3mf", fileSize: 4 },
            { id: "instance-third", title: "cube-third.3mf", fileSize: 4 },
            { id: "instance-fourth", title: "cube-fourth.3mf", fileSize: 4 },
          ],
        });
      if (url.startsWith("https://makerworld.bblmw.com/")) {
        return new Response("mesh", {
          status: 200,
          headers: { "Content-Type": "model/3mf" },
        });
      }
      if (url.endsWith("/capture-upload-slots")) {
        const body = JSON.parse(stringBody(options));
        return response(
          {
            item: { id: 72 },
            slots: [
              {
                id: "slot-makerworld",
                role: "file",
                source_file_id: "instance-alt",
                filename: "cube-alt.3mf",
                media_type: "model/3mf",
                size_bytes: 4,
                sha256: body.files[0].sha256,
              },
            ],
          },
          201,
        );
      }
      if (url.endsWith("/capture-upload-slots/slot-makerworld"))
        return new Response(null, { status: 204 });
      if (url.endsWith("/capture-upload-finalize")) return response({ id: 72, state: "review" });
      throw new Error(`Unexpected MakerWorld request: ${url}`);
    });
    vi.stubGlobal("fetch", fetchImpl);

    await import("../popup.ts");
    await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
    button("#capture").click();
    await vi.waitFor(() => expect(element("#candidate-panel").hidden).toBe(false));

    expect(document.querySelector(".publication-gallery")).toBeNull();
    expect(element("#candidate-panel legend").textContent).toBe("Select MakerWorld packages");
    const candidates = document.querySelectorAll<HTMLInputElement>("#candidate-list input");
    expect(candidates).toHaveLength(4);
    expect([...candidates].every((input) => !input.checked)).toBe(true);
    candidates[1]?.click();
    button("#capture").click();
    await vi.waitFor(() =>
      expect(element("#status").textContent).toContain("Sent to Pending Imports"),
    );

    const executeScript = vi.mocked(fakeBrowser.scripting.executeScript);
    const linkRequest = executeScript.mock.calls.find(([details]) => {
      const args = details.args;
      return (
        Array.isArray(args) && args[0] && typeof args[0] === "object" && "selectedIds" in args[0]
      );
    });
    expect(linkRequest?.[0].args?.[0]).toMatchObject({ selectedIds: ["instance-alt"] });
    expect(fetchImpl.mock.calls.some(([url]) => url.endsWith("/capture-capabilities"))).toBe(false);
    expect(fetchImpl.mock.calls.some(([url]) => url.endsWith("/api/v1/inbox"))).toBe(false);
    expect(fetchImpl.mock.calls.some(([url]) => url.endsWith("/browser-upload"))).toBe(false);
    const createCall = fetchImpl.mock.calls.find(([url]) => url.endsWith("/capture-upload-slots"));
    if (!createCall?.[1]) throw new Error("Missing MakerWorld durable slot request");
    const createBody = stringBody(createCall[1]);
    expect(JSON.parse(createBody)).toMatchObject({
      capture_source: { provider: "makerworld", source_item_id: "1234" },
      files: [{ id: "instance-alt", filename: "cube-alt.3mf", size_bytes: 4 }],
    });
    expect(JSON.parse(createBody)).not.toHaveProperty("on_ready");
    expect(createBody).not.toContain("signed-secret");
    expect(JSON.stringify(await fakeBrowser.storage.local.get())).not.toContain("signed-secret");
    expect(button("#open-inbox").dataset.url).toBe(`${pairedDevice.vault}/inbox/72`);
  });

  it.each([
    { selection: "a subset in cover order", expected: ["source-image-3", "source-image-1"] },
    { selection: "no images", expected: [] },
    { selection: "a replacement cover", expected: ["source-image-1", "source-image-2"] },
    {
      selection: "all images after restoring",
      expected: ["source-image-1", "source-image-2", "source-image-3"],
    },
    { selection: "an unavailable gallery", expected: [] },
  ])("confirms the only MakerWorld package with $selection", async ({ selection, expected }) => {
    await fakeBrowser.storage.local.set(pairedDevice);
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "Torch planter",
        url: "https://makerworld.com/en/models/52226#profileId-58047",
      },
    ]);
    fakeBrowser.scripting.executeScript = vi
      .fn()
      .mockResolvedValueOnce([{ result: null }])
      .mockResolvedValueOnce([{ result: { pageTitle: "Torch planter", jsonLd: [] } }])
      .mockResolvedValueOnce([
        {
          result: {
            ok: true,
            metadata: {
              fixtureVersion: "makerworld-design-service-v1",
              sourceItemId: "52226",
              source: { title: "Torch planter" },
              files: [{ id: "58047", filename: "planter.3mf", fileType: "other" }],
            },
          },
        },
      ])
      .mockResolvedValueOnce([
        {
          result:
            selection === "an unavailable gallery"
              ? Array.from({ length: 130 }, (_, i) => `https://makerworld.bblmw.com/${i}.png`)
              : ["one", "two", "three"].map((name) => `https://makerworld.bblmw.com/${name}.png`),
        },
      ])
      .mockResolvedValueOnce([
        {
          result: {
            ok: true,
            links: [{ id: "58047", url: "https://makerworld.bblmw.com/planter.3mf" }],
          },
        },
      ]);
    const requests: string[] = [];
    const fetchImpl = vi.fn(async (input: RequestInfo | URL, options: RequestInit = {}) => {
      const path = new URL(String(input)).pathname;
      if (path.endsWith("/health"))
        return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
      if (path.endsWith("/capture-capabilities"))
        return response({
          owner_user_id: 9,
          import_intent: true,
          resumable_slots: true,
          resumable_gallery: true,
        });
      if (path.endsWith("/capture-source-status")) return response([]);
      if (path.endsWith("/capture-sessions")) {
        requests.push(stringBody(options));
        return response({ item: { id: 90, state: "completed" }, slots: [], recoverable: false });
      }
      if (path.endsWith("/capture-status"))
        return response({
          state: "completed",
          completion: "complete",
          resulting_model_id: 91,
          collection_name: "Torch planter",
        });
      throw new Error("Unexpected capture write");
    });
    vi.stubGlobal("fetch", fetchImpl);
    await import("../popup.ts");
    await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));

    expect(button("#capture").textContent).toBe("Review files and images");
    button("#capture").click();
    await vi.waitFor(() => expect(button("#capture").textContent).toBe("Import"));
    expect(requests).toEqual([]);
    expect(element("#file-label").textContent).toBe("Packages");
    expect(element("#file-count").textContent).toBe("1 of 1");
    button("#change-files").click();
    expect(element("#candidate-panel").hidden).toBe(false);
    expect(document.querySelector<HTMLInputElement>("#candidate-list input")?.checked).toBe(true);
    button("#files-back").click();
    expect(element("#candidate-panel").hidden).toBe(true);

    if (selection === "an unavailable gallery") {
      expect(element(".publication-gallery legend").textContent).toBe("Gallery unavailable");
      expect(element("#image-count").textContent).toBe("Unavailable");
    } else {
      button("#change-images").click();
      const images = [...document.querySelectorAll<HTMLInputElement>(".gallery-grid input")];
      const covers = [...document.querySelectorAll<HTMLButtonElement>(".gallery-set-cover")];
      const bulk = button(".gallery-toggle");
      const chosen = () => covers.map((cover) => cover.getAttribute("aria-pressed") === "true");
      expect(images.map((input) => input.checked)).toEqual([true, true, true]);
      expect(chosen()).toEqual([true, false, false]);
      if (selection === "a subset in cover order") {
        covers[2].click();
        images[1].click();
        expect(chosen()).toEqual([false, false, true]);
        expect(element("#image-count").textContent).toBe("2 of 3");
      } else if (selection === "a replacement cover") {
        covers[2].click();
        images[2].click();
        expect(chosen()).toEqual([true, false, false]);
      } else {
        bulk.click();
        expect(images.map((input) => input.checked)).toEqual([false, false, false]);
        expect(chosen()).toEqual([false, false, false]);
        if (selection === "all images after restoring") {
          bulk.click();
          expect(images.map((input) => input.checked)).toEqual([true, true, true]);
        }
      }
      button("#page-done").click();
      expect(element("#import-panel").dataset.page).toBeUndefined();
    }

    button("#capture").click();
    await vi.waitFor(() => expect(button("#open-inbox").textContent).toBe("Open in PrintStash"));
    expect(requests.map((body) => JSON.parse(body))).toEqual([
      expect.objectContaining({
        on_ready: "import",
        files: [expect.objectContaining({ id: "58047" })],
        ...(expected.length
          ? { gallery: expected.map((name) => expect.objectContaining({ name })) }
          : {}),
      }),
    ]);
    if (!expected.length) expect(JSON.parse(requests[0])).not.toHaveProperty("gallery");
  });

  it("hides the transfer bar once the files have arrived and PrintStash imports them", async () => {
    await fakeBrowser.storage.local.set(pairedDevice);
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "Torch planter",
        url: "https://makerworld.com/en/models/52226#profileId-58047",
      },
    ]);
    fakeBrowser.scripting.executeScript = vi
      .fn()
      .mockResolvedValueOnce([{ result: null }])
      .mockResolvedValueOnce([{ result: { pageTitle: "Torch planter", jsonLd: [] } }])
      .mockResolvedValueOnce([
        {
          result: {
            ok: true,
            metadata: {
              fixtureVersion: "makerworld-design-service-v1",
              sourceItemId: "52226",
              source: { title: "Torch planter" },
              files: [{ id: "58047", filename: "planter.3mf", fileType: "other" }],
            },
          },
        },
      ])
      .mockResolvedValueOnce([{ result: [] }])
      .mockResolvedValueOnce([
        {
          result: {
            ok: true,
            links: [{ id: "58047", url: "https://makerworld.bblmw.com/planter.3mf" }],
          },
        },
      ]);
    // Bytes go through fetch, so every request stays in this test.
    vi.stubGlobal("XMLHttpRequest", undefined);
    const importing = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, options: RequestInit = {}) => {
        const url = new URL(String(input));
        const path = url.pathname;
        if (path.endsWith("/health"))
          return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
        if (path.endsWith("/capture-capabilities"))
          return response({
            owner_user_id: 9,
            import_intent: true,
            resumable_slots: true,
            resumable_gallery: true,
          });
        if (path.endsWith("/capture-source-status")) return response([]);
        if (path.endsWith("/capture-sessions"))
          return response({ item: { id: 90, state: "captured" }, slots: [], recoverable: true });
        if (url.href === "https://makerworld.bblmw.com/planter.3mf")
          return new Response(new Uint8Array([1, 2, 3, 4]), {
            headers: { "Content-Type": "application/octet-stream", "Content-Length": "4" },
          });
        if (path.endsWith("/90/capture-files"))
          return response({
            ...JSON.parse(stringBody(options)),
            id: "slot-1",
            source_file_id: "58047",
          });
        if (path.endsWith("/capture-upload-slots/slot-1")) return response({});
        if (path.endsWith("/90/capture-upload-finalize")) return response({ id: 90 });
        if (path.endsWith("/90/capture-status")) return importing.promise;
        throw new Error(`Unexpected request: ${url.href}`);
      }),
    );
    await import("../popup.ts");
    await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
    button("#capture").click();
    await vi.waitFor(() => expect(button("#capture").textContent).toBe("Import"));
    button("#capture").click();

    await vi.waitFor(() =>
      expect(element("#status").textContent).toContain("Importing into PrintStash…"),
    );
    expect(element("#transfer-progress").hidden).toBe(true);
    expect(element("#transfer-bar").getAttribute("aria-valuenow")).toBe("0");

    importing.resolve(
      response({ state: "completed", completion: "complete", resulting_model_id: 91 }),
    );
    await vi.waitFor(() => expect(button("#open-inbox").textContent).toBe("Open in PrintStash"));
    expect(element("#transfer-progress").hidden).toBe(true);
  });

  describe("while PrintStash adds the files", () => {
    const planterPage = "https://makerworld.com/en/models/52226#profileId-58047";

    /** Import one MakerWorld package up to the point where only PrintStash is working. */
    async function importPlanter() {
      await fakeBrowser.storage.local.set(pairedDevice);
      fakeBrowser.tabs.query = vi
        .fn()
        .mockResolvedValue([{ id: 42, title: "Torch planter", url: planterPage }]);
      fakeBrowser.scripting.executeScript = vi
        .fn()
        .mockResolvedValueOnce([{ result: null }])
        .mockResolvedValueOnce([{ result: { pageTitle: "Torch planter", jsonLd: [] } }])
        .mockResolvedValueOnce([
          {
            result: {
              ok: true,
              metadata: {
                fixtureVersion: "makerworld-design-service-v1",
                sourceItemId: "52226",
                source: { title: "Torch planter" },
                files: [{ id: "58047", filename: "planter.3mf", fileType: "other" }],
              },
            },
          },
        ])
        .mockResolvedValueOnce([{ result: [] }])
        .mockResolvedValueOnce([
          {
            result: {
              ok: true,
              links: [{ id: "58047", url: "https://makerworld.bblmw.com/planter.3mf" }],
            },
          },
        ]);
      vi.stubGlobal("XMLHttpRequest", undefined);
      const importing = deferred<Response>();
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: RequestInfo | URL, options: RequestInit = {}) => {
          const url = new URL(String(input));
          const path = url.pathname;
          if (path.endsWith("/health"))
            return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
          if (path.endsWith("/capture-capabilities"))
            return response({
              owner_user_id: 9,
              import_intent: true,
              resumable_slots: true,
              resumable_gallery: true,
            });
          if (path.endsWith("/capture-source-status")) return response([]);
          if (path.endsWith("/capture-sessions"))
            return response({ item: { id: 90, state: "captured" }, slots: [], recoverable: true });
          if (url.href === "https://makerworld.bblmw.com/planter.3mf")
            return new Response(new Uint8Array([1, 2, 3, 4]), {
              headers: { "Content-Type": "application/octet-stream", "Content-Length": "4" },
            });
          if (path.endsWith("/90/capture-files"))
            return response({
              ...JSON.parse(stringBody(options)),
              id: "slot-1",
              source_file_id: "58047",
            });
          if (path.endsWith("/capture-upload-slots/slot-1")) return response({});
          if (path.endsWith("/90/capture-upload-finalize")) return response({ id: 90 });
          if (path.endsWith("/90/capture-status")) return importing.promise;
          throw new Error(`Unexpected request: ${url.href}`);
        }),
      );
      await import("../popup.ts");
      await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
      button("#capture").click();
      await vi.waitFor(() => expect(button("#capture").textContent).toBe("Import"));
      button("#capture").click();
      await vi.waitFor(() =>
        expect(element("#status").textContent).toContain("Importing into PrintStash…"),
      );
      return importing;
    }

    it("remembers the capture for History", async () => {
      await importPlanter();

      expect(await fakeBrowser.storage.local.get("recentCaptures")).toEqual({
        recentCaptures: [{ vault: pairedVault, itemId: 90, title: "Torch planter" }],
      });
    });

    it("notifies other extension views using only the publication identity", async () => {
      const announce = vi.fn().mockResolvedValue(false);
      fakeBrowser.runtime.sendMessage = announce;
      const importing = await importPlanter();
      const notice = { type: "printstash-source-updated", provider: "makerworld", itemId: "52226" };
      expect(announce.mock.calls).toEqual([[notice]]);
      importing.resolve(
        response({ state: "completed", completion: "complete", resulting_model_id: 91 }),
      );
      await vi.waitFor(() => expect(announce.mock.calls).toEqual([[notice], [notice]]));
    });

    it("keeps its active transfer during another window's update", async () => {
      const importing = await importPlanter();
      await sourceUpdate("makerworld", "52226");
      await settle();
      expect(element("#import-progress").hidden).toBe(false);
      const reads = vi
        .mocked(fetch)
        .mock.calls.filter(([url]) => String(url).includes("capture-source-status"));
      expect(reads).toHaveLength(1);
      importing.resolve(
        response({ state: "completed", completion: "complete", resulting_model_id: 91 }),
      );
      await vi.waitFor(() =>
        expect(button("#open-inbox").dataset.url).toBe(pairedVault + "/models/91"),
      );
    });

    it("replaces the import form with progress", async () => {
      await importPlanter();

      expect(element("#import-progress").hidden).toBe(false);
      expect(element("#import-progress-title").textContent).toBe("Adding to your library");
      expect(element("#import-panel").dataset.importing).toBe("confirming");
      expect(button("#capture").hidden).toBe(true);
    });

    it("offers PrintStash without waiting for the import", async () => {
      await importPlanter();

      button("#open-pending").click();

      expect(fakeBrowser.tabs.create).toHaveBeenCalledWith({
        url: "https://prints.example.com/inbox/90",
      });
    });

    it("stops waiting without calling the import cancelled", async () => {
      await importPlanter();

      expect(button("#cancel-import").textContent).toBe("Stop waiting");
      button("#cancel-import").click();

      await settle();

      expect(element("#status").textContent).toContain("Import continues in PrintStash.");
      expect(button("#open-inbox").textContent).toBe("Open in PrintStash");
      expect(element("#import-progress").hidden).toBe(true);
    });

    it("keeps the submitted intent while the preference changes", async () => {
      const importing = await importPlanter();
      await fakeBrowser.storage.local.set({ "capture.review-before-importing": true });
      await vi.waitFor(() =>
        expect(requiredElement("#review-before-importing", HTMLInputElement).checked).toBe(true),
      );
      importing.resolve(
        response({ state: "completed", completion: "complete", resulting_model_id: 91 }),
      );
      await vi.waitFor(() =>
        expect(button("#open-inbox").dataset.url).toBe(pairedVault + "/models/91"),
      );
    });

    it("keeps the affected model beside a review reason", async () => {
      const importing = await importPlanter();
      importing.resolve(response({ state: "review", review_reason: "destination_not_editable" }));
      await vi.waitFor(() => expect(button("#open-inbox").hidden).toBe(false));
      expect(element("#page").textContent).toBe("Torch planter");
      expect(element("#page-context").closest("[hidden]")).toBeNull();
      expect(element("#status-message").textContent).toContain("collection you can edit");
      expect(button("#open-inbox").dataset.url).toBe(pairedVault + "/inbox/90");
      expect(element("#import-panel").hidden).toBe(true);
    });

    it("shows only the receipt once the import completes", async () => {
      const importing = await importPlanter();

      importing.resolve(
        response({ state: "completed", completion: "complete", resulting_model_id: 91 }),
      );

      await vi.waitFor(() => expect(button("#open-inbox").textContent).toBe("Open in PrintStash"));
      expect(element("#import-progress").hidden).toBe(true);
      expect(element("#import-panel").dataset.importing).toBeUndefined();
      expect(element("#open-pending").hidden).toBe(true);
    });
  });

  it("stops using a connection removed in another window", async () => {
    await fakeBrowser.storage.local.set(pairedDevice);
    vi.stubGlobal("fetch", async (input: RequestInfo | URL) =>
      String(input).endsWith("/health") ? readyVault() : response({}),
    );
    await import("../popup.ts");
    await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));

    await fakeBrowser.storage.local.remove(["deviceCredential"]);

    await vi.waitFor(() => expect(button("#capture").hidden).toBe(true));
    expect(element("#status").textContent).toContain("changed in another window");
  });

  it("enables Import when the capture settings never answer", async () => {
    vi.stubGlobal("__PRINTSTASH_CAPTURE_TIMEOUT_MS__", 30);
    await fakeBrowser.storage.local.set(pairedDevice);
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, options: RequestInit = {}) => {
      const url = String(input);
      if (url.endsWith("/health"))
        return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
      return new Promise<Response>((_resolve, reject) =>
        options.signal?.addEventListener("abort", () => reject(new DOMException("", "AbortError"))),
      );
    });
    await import("../popup.ts");

    await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
  });

  it.each([
    ["closed", []],
    ["unsupported", [{ id: 42, url: "https://www.printables.com/" }]],
    [
      "different profile",
      [{ id: 42, url: "https://www.printables.com/model/3161-3d-benchy#file-42" }],
    ],
  ] as const)("stops a stale submission when the source is %s", async (reason, pages) => {
    await fakeBrowser.storage.local.set(pairedDevice);
    const requests: string[] = [];
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, options: RequestInit = {}) => {
      const url = new URL(String(input));
      if (options.method === "POST") requests.push(url.pathname);
      return url.pathname.endsWith("/health") ? readyVault() : response({});
    });
    await import("../popup.ts");
    await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue(pages);
    vi.mocked(fakeBrowser.scripting.executeScript).mockClear();
    button("#capture").click();
    await vi.waitFor(() =>
      expect(element("#status").textContent).toContain(
        reason === "different profile" ? "another file" : "Reopen",
      ),
    );
    expect(fakeBrowser.scripting.executeScript).not.toHaveBeenCalled();
    expect(requests).toEqual([]);
  });

  it("does not import once the tab shows another publication", async () => {
    await fakeBrowser.storage.local.set(pairedDevice);
    const requests: string[] = [];
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, options: RequestInit = {}) => {
      const url = new URL(String(input));
      requests.push(`${options.method ?? "GET"} ${url.pathname}`);
      if (url.pathname.endsWith("/health")) return readyVault();
      return response({});
    });
    await import("../popup.ts");
    await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "GTA wasted lamp",
        url: "https://www.printables.com/model/999-gta-wasted-lamp",
      },
    ]);

    vi.mocked(fakeBrowser.scripting.executeScript).mockClear();

    button("#capture").click();

    await vi.waitFor(() =>
      expect(element("#status").textContent).toContain("This tab now shows another model."),
    );
    expect(element("#page").textContent).toContain("GTA wasted lamp");
    expect(fakeBrowser.scripting.executeScript).not.toHaveBeenCalled();
    expect(requests.filter((request) => request.startsWith("POST"))).toEqual([]);
  });

  it("shows the whole transfer's progress while a package downloads, and clears it on cancel", async () => {
    await fakeBrowser.storage.local.set(pairedDevice);
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "Torch planter",
        url: "https://makerworld.com/en/models/52226#profileId-58047",
      },
    ]);
    fakeBrowser.scripting.executeScript = vi
      .fn()
      .mockResolvedValueOnce([{ result: null }])
      .mockResolvedValueOnce([{ result: { pageTitle: "Torch planter", jsonLd: [] } }])
      .mockResolvedValueOnce([
        {
          result: {
            ok: true,
            metadata: {
              fixtureVersion: "makerworld-design-service-v1",
              sourceItemId: "52226",
              source: { title: "Torch planter" },
              files: [{ id: "58047", filename: "planter.3mf", fileType: "other" }],
            },
          },
        },
      ])
      .mockResolvedValueOnce([
        {
          result: ["one", "two", "three"].map((name) => `https://makerworld.bblmw.com/${name}.png`),
        },
      ])
      .mockResolvedValueOnce([
        {
          result: {
            ok: true,
            links: [{ id: "58047", url: "https://makerworld.bblmw.com/planter.3mf" }],
          },
        },
      ]);
    // Half of the package arrives, then the download waits.
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new Uint8Array([1, 2]));
      },
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = new URL(String(input));
        if (url.pathname.endsWith("/health"))
          return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
        if (url.pathname.endsWith("/capture-capabilities"))
          return response({
            owner_user_id: 9,
            import_intent: true,
            resumable_slots: true,
            resumable_gallery: true,
          });
        if (url.pathname.endsWith("/capture-source-status")) return response([]);
        if (url.pathname.endsWith("/capture-sessions"))
          return response({ item: { id: 90, state: "captured" }, slots: [], recoverable: true });
        if (url.href === "https://makerworld.bblmw.com/planter.3mf")
          return new Response(body, {
            headers: { "Content-Type": "application/octet-stream", "Content-Length": "4" },
          });
        throw new Error(`Unexpected request: ${url.href}`);
      }),
    );
    await import("../popup.ts");
    await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
    button("#capture").click();
    await vi.waitFor(() => expect(button("#capture").textContent).toBe("Import"));
    expect(element("#transfer-progress").hidden).toBe(true);

    button("#capture").click();
    await vi.waitFor(() => expect(element("#transfer-bytes").textContent).toContain("50%"));
    // The step keeps naming the file while its bytes move.
    expect(element("#status").textContent).toContain("Downloading 1/1: planter.3mf");
    expect(element("#transfer-progress").hidden).toBe(false);
    expect(element("#transfer-bytes").textContent).toBe("Downloading 0.0 MiB · 50%");
    // One package and three images: half of the first download is 1/16.
    expect(element("#transfer-bar").getAttribute("aria-valuenow")).toBe("6");
    expect(element("#transfer-bar").style.getPropertyValue("--transfer-fraction")).toBe("0.0625");

    button("#cancel-import").click();
    expect(element("#status").textContent).toContain("Import cancelled.");
    expect(element("#transfer-progress").hidden).toBe(true);
    expect(element("#transfer-bar").getAttribute("aria-valuenow")).toBe("0");
  });

  it("tries the automatic import again after signing in, without a chosen file", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "Calibration cube",
        url: "https://makerworld.com/en/models/1234-calibration-cube",
      },
    ]);
    const metadataRequests = () =>
      vi
        .mocked(fakeBrowser.scripting.executeScript)
        .mock.calls.filter(
          ([details]) =>
            Array.isArray(details.args) &&
            details.args[0] !== null &&
            typeof details.args[0] === "object" &&
            "sourceItemId" in details.args[0],
        ).length;
    fakeBrowser.scripting.executeScript = vi.fn(async (details: { args?: unknown[] }) => {
      const first = details.args?.[0];
      if (first && typeof first === "object" && "sourceItemId" in first)
        return [{ frameId: 0, result: { ok: false, code: "auth_required" } }];
      if (first && typeof first === "object" && "maxScripts" in first)
        return [{ frameId: 0, result: { pageTitle: "Calibration cube", jsonLd: [] } }];
      return [{ frameId: 0, result: null }];
    }) as never;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/capture-capabilities")) return response({}, 404);
        if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
        if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
        if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
        throw new Error(`Unexpected request: ${url}`);
      }),
    );

    await import("../popup.ts");
    await settle();
    button("#capture").click();
    for (let attempt = 0; attempt < 6; attempt += 1) await settle();
    expect(element("#manual-file-panel").hidden).toBe(false);
    expect(button("#capture").textContent).toBe("Check for files again");
    expect(metadataRequests()).toBe(1);

    button("#capture").click();
    for (let attempt = 0; attempt < 6; attempt += 1) await settle();
    expect(metadataRequests()).toBe(2);
    expect(element("#status").textContent).not.toContain("Choose a downloaded model file before");

    const input = requiredElement("#manual-file", HTMLInputElement);
    const file = new File(["mesh"], "cube.3mf");
    Object.defineProperty(input, "files", { value: { item: () => file, 0: file, length: 1 } });
    input.dispatchEvent(new Event("change"));
    expect(button("#capture").textContent).toBe("Upload selected file");
  });

  describe("preserving the Printables review", () => {
    const running: Record<string, unknown>[] = [];
    let whileReading: (() => void) | undefined;
    afterEach(() => {
      running.splice(0);
      whileReading = undefined;
    });

    async function reviewedModel(
      fileIds = ["19"],
      imageCount = 3,
      status = () => response([]),
      support: Record<string, unknown> = { grouping: true },
      links?: (variables: { files: { ids: string[] }[] }) => unknown,
    ) {
      await fakeBrowser.storage.local.set(pairedDevice);
      fakeBrowser.scripting.executeScript = printablesTab();
      fakeBrowser.runtime.getPlatformInfo = vi.fn().mockResolvedValue({ os: "linux" }) as never;
      const sessions: Record<string, unknown>[] = [];
      vi.stubGlobal("fetch", async (input: RequestInfo | URL, init: RequestInit = {}) => {
        const path = new URL(String(input)).pathname;
        if (path.endsWith("/health"))
          return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
        if (path.endsWith("/capture-capabilities"))
          return response({
            owner_user_id: 9,
            import_intent: true,
            resumable_slots: true,
            resumable_gallery: true,
            ...support,
          });
        if (path.endsWith("/capture-source-status")) return status();
        if (path.endsWith("/graphql/")) {
          const { query, variables } = JSON.parse(stringBody(init));
          if (query.includes("getDownloadLink"))
            return response({
              data: { getDownloadLink: links ? links(variables) : { ok: false, output: null } },
            });
          whileReading?.();
          return response({
            data: {
              print: {
                id: "3161",
                name: "3D Benchy",
                user: { id: "17", publicUsername: "Studio" },
                stls: fileIds.map((id) => ({ id, name: `boat-${id}.stl`, fileSize: 4 })),
                images: Array.from({ length: imageCount }, (_, index) => ({
                  filePath: `media/prints/3161/images/boat${index + 1}.png`,
                })),
              },
            },
          });
        }
        if (path.endsWith("/capture-sessions")) {
          sessions.push(JSON.parse(stringBody(init)));
          return response({ item: { id: 90, state: "completed" }, slots: [], recoverable: false });
        }
        if (path.endsWith("/capture-status"))
          return response(
            running.shift() ?? {
              state: "completed",
              completion: "complete",
              resulting_model_id: 91,
            },
          );
        throw new Error("Unplanned transfer");
      });
      await import("../popup.ts");
      await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
      button("#capture").click();
      await vi.waitFor(() =>
        expect(element("#image-count").textContent).toBe(`${imageCount} of ${imageCount}`),
      );
      button("#change-images").click();
      document.querySelectorAll<HTMLButtonElement>(".gallery-set-cover")[2].click();
      document.querySelectorAll<HTMLInputElement>(".gallery-grid input")[1].click();
      button("#page-done").click();
      return sessions;
    }

    const groupParts = () => requiredElement("#group-parts", HTMLInputElement);
    const noHistory = () => response([]);
    const grantLinks = ({ files }: { files: { ids: string[] }[] }) => ({
      ok: true,
      output: {
        files: files
          .flatMap(({ ids }) => ids)
          .map((id) => ({ id, link: `https://files.printables.com/boat-${id}.stl?token=test` })),
      },
    });
    async function importReviewed() {
      button("#capture").click();
      await vi.waitFor(() => expect(button("#open-inbox").hidden).toBe(false));
    }
    function attachFile(name: string) {
      const input = requiredElement("#manual-file", HTMLInputElement);
      const file = new File(["archive"], name);
      Object.defineProperty(input, "files", {
        configurable: true,
        value: { 0: file, item: () => file, length: 1 },
      });
      input.dispatchEvent(new Event("change"));
    }

    it("groups several files unless the user keeps them separate", async () => {
      const sessions = await reviewedModel(
        ["19", "20"],
        3,
        noHistory,
        { grouping: true },
        grantLinks,
      );
      expect(element("#file-count").textContent).toBe("2 of 2");
      expect(element("#grouping-field").hidden).toBe(false);
      expect(element("#grouping-hint").textContent).toBe("Each file becomes a part.");
      expect(element("#pieces-field").hidden).toBe(true);
      expect(groupParts().checked).toBe(true);

      await importReviewed();

      expect(sessions).toMatchObject([{ grouping: "multipart" }]);
    });

    it("sends and remembers the choice to import separately", async () => {
      const sessions = await reviewedModel(
        ["19", "20"],
        3,
        noHistory,
        { grouping: true },
        grantLinks,
      );
      groupParts().click();

      await importReviewed();

      expect(sessions).toMatchObject([{ grouping: "separate" }]);
      expect(Object.values(await fakeBrowser.storage.local.get(null))).toContainEqual(
        expect.objectContaining({ grouped: false }),
      );
    });

    const secondPress = (selector: string) =>
      button(selector).dispatchEvent(new MouseEvent("click", { bubbles: true, detail: 2 }));

    it.each([
      { press: "double click", detail: 2 },
      { press: "slow double click", detail: 1 },
    ])("keeps importing after a $press on Import", async ({ detail }) => {
      const sessions = await reviewedModel(["19"], 3, noHistory, {}, grantLinks);
      button("#capture").click();
      expect(button("#cancel-import").hidden).toBe(false);

      button("#cancel-import").dispatchEvent(new MouseEvent("click", { bubbles: true, detail }));

      await vi.waitFor(() => expect(button("#open-inbox").hidden).toBe(false));
      expect(sessions).toHaveLength(1);
      expect(element("#status").textContent).not.toContain("cancelled");
    });

    it.each([
      { who: "someone naming a tag", typing: true, moves: 0 },
      { who: "someone waiting", typing: false, moves: 1 },
    ])("moves the focus to Import $moves times for $who", async ({ typing, moves }) => {
      const focus = vi.spyOn(button("#capture"), "focus");
      const tags = requiredElement("#capture-tags", HTMLInputElement);
      let editable = false;
      whileReading = () => {
        editable = !tags.matches(":disabled");
        if (typing) tags.focus();
      };

      await reviewedModel(["19"]);

      expect(editable).toBe(true);
      expect(focus).toHaveBeenCalledTimes(moves);
    });

    it("counts the files PrintStash has added while it imports", async () => {
      running.push({ state: "importing", imported_files: 1 });
      await reviewedModel(["19", "20"], 3, noHistory, {}, grantLinks);

      button("#capture").click();

      await vi.waitFor(() =>
        expect(element("#transfer-bytes").textContent).toBe("1 of 2 files added"),
      );
      expect(element("#transfer-bar").getAttribute("aria-valuenow")).toBe("50");
      await vi.waitFor(() => expect(button("#open-inbox").hidden).toBe(false));
      expect(element("#transfer-progress").hidden).toBe(true);
    });

    it("shows no count when the server does not report one", async () => {
      running.push({ state: "importing" });
      await reviewedModel(["19", "20"], 3, noHistory, {}, grantLinks);

      button("#capture").click();

      await vi.waitFor(() => expect(running).toEqual([]));
      expect(element("#transfer-progress").hidden).toBe(true);
    });

    it("does not start an import from a double click on Done", async () => {
      const sessions = await reviewedModel(["19"], 3, noHistory, {}, grantLinks);
      button("#change-files").click();
      button("#page-done").click();

      secondPress("#capture");
      await settle();

      expect(element("#import-panel").dataset.importing).toBeUndefined();
      expect(sessions).toEqual([]);
    });

    it("returns to the summary with Escape before leaving the panel", async () => {
      await reviewedModel(["19", "20"]);
      button("#change-files").click();
      const escape = () => {
        const event = new KeyboardEvent("keydown", {
          key: "Escape",
          bubbles: true,
          cancelable: true,
        });
        document.body.dispatchEvent(event);
        return event.defaultPrevented;
      };

      expect(escape()).toBe(true);
      expect(element("#import-panel").dataset.page).toBeUndefined();
      expect(document.activeElement).toBe(button("#change-files"));
      expect(escape()).toBe(false);
    });

    it("does not offer grouping for a single file", async () => {
      const sessions = await reviewedModel(["19"], 3, noHistory, { grouping: true }, grantLinks);
      expect(element("#grouping-field").hidden).toBe(true);

      await importReviewed();

      expect(sessions[0]).not.toHaveProperty("grouping");
    });

    it("does not offer grouping on a server without it", async () => {
      const sessions = await reviewedModel(["19", "20"], 3, noHistory, {}, grantLinks);
      expect(element("#grouping-field").hidden).toBe(true);

      await importReviewed();

      expect(sessions[0]).not.toHaveProperty("grouping");
    });

    it("offers grouping for an attached ZIP and not for an attached model", async () => {
      await reviewedModel(["19"]);
      attachFile("all-model-files.zip");
      expect(element("#grouping-field").hidden).toBe(false);
      expect(element("#grouping-hint").textContent).toContain("ZIP share one model");

      attachFile("boat.stl");

      expect(element("#grouping-field").hidden).toBe(true);
    });

    it("replaces a stale review when another window imports the same source", async () => {
      const status = vi
        .fn()
        .mockReturnValueOnce(response([]))
        .mockImplementation(() =>
          response([
            { id: 12, state: "completed", completion: "complete", resulting_model_id: 37 },
          ]),
        );
      const sessions = await reviewedModel(["19"], 3, status);
      button("#change-images").click();
      await sourceUpdate();
      await vi.waitFor(() =>
        expect(button("#open-inbox").dataset.url).toBe(pairedVault + "/models/37"),
      );
      expect(button("#capture").hidden).toBe(true);
      expect(element("#import-panel").dataset.page).toBeUndefined();
      expect(button("#import-again").hidden).toBe(false);
      button("#import-again").click();
      await vi.waitFor(() => expect(element("#image-count").textContent).toBe("3 of 3"));
      expect(sessions).toEqual([]);
    });

    it("follows another window's import through completion", async () => {
      const status = vi
        .fn()
        .mockReturnValueOnce(response([]))
        .mockReturnValueOnce(response([{ id: 12, state: "importing", completion: null }]))
        .mockReturnValueOnce(
          response([
            { id: 12, state: "completed", completion: "complete", resulting_model_id: 37 },
          ]),
        );
      await reviewedModel(["19"], 3, status);
      await sourceUpdate();
      await vi.waitFor(() =>
        expect(button("#open-inbox").dataset.url).toBe(pairedVault + "/inbox/12"),
      );
      expect(button("#import-again").hidden).toBe(true);
      await sourceUpdate();
      await vi.waitFor(() =>
        expect(button("#open-inbox").dataset.url).toBe(pairedVault + "/models/37"),
      );
      expect(button("#import-again").hidden).toBe(false);
    });

    it("keeps a review until the server confirms the other window's capture", async () => {
      const status = vi.fn(() => response([]));
      await reviewedModel(["19"], 3, status);
      const tags = requiredElement("#capture-tags", HTMLInputElement);
      tags.value = "unsent";
      await sourceUpdate();
      await vi.waitFor(() => expect(status).toHaveBeenCalledTimes(2));
      await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
      expect(tags.value).toBe("unsent");
      expect(element("#image-count").textContent).toBe("2 of 3");
      expect(button("#open-inbox").hidden).toBe(true);
    });

    it("ignores unrelated capture notices", async () => {
      const status = vi.fn(() => response([]));
      await reviewedModel(["19"], 3, status);
      await sourceUpdate("thingiverse");
      await sourceUpdate("printables", "999");
      await sourceUpdate("printables", "3161", {
        id: "other",
        url: fakeBrowser.runtime.getURL("/popup.html"),
      });
      await sourceUpdate("printables", "3161", {
        id: fakeBrowser.runtime.id,
        url: "https://www.printables.com/",
      });
      await settle();
      expect(status).toHaveBeenCalledTimes(1);
      expect(element("#image-count").textContent).toBe("2 of 3");
    });

    function chooseCover() {
      const input = requiredElement("#capture-cover", HTMLInputElement);
      const files = [new File(["local"], "local.png", { type: "image/png" })];
      Object.defineProperty(input, "files", { value: files });
      vi.spyOn(input, "value", "set").mockImplementation(() => {
        files.length = 0;
      });
      input.dispatchEvent(new Event("change"));
    }

    it("previews the effective cover across local changes", async () => {
      await reviewedModel();
      const preview = requiredElement("#page-thumb", HTMLImageElement);
      chooseCover();
      expect(preview.src).toBe("blob:test-cover");
      button("#change-images").click();
      expect(element(".gallery-set-cover[aria-pressed=true]").textContent).toBe("First");
      expect(element(".gallery-set-cover").getAttribute("aria-label")).toContain(
        "after your cover",
      );
      button("#page-done").click();
      button("#remove-cover").click();
      expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:test-cover");
      expect(preview.src).toContain("boat3.png");
      expect(element(".gallery-set-cover[aria-pressed=true]").textContent).toBe("Cover");
    });

    it("counts a local cover towards the image limit before sending", async () => {
      const sessions = await reviewedModel(["19"], 64);
      chooseCover();
      expect(element("#image-count").textContent).toBe("63 of 64");
      expect(button("#capture").disabled).toBe(false);
      button("#change-images").click();
      button(".gallery-toggle").click();
      button("#page-done").click();
      expect(button("#capture").disabled).toBe(true);
      expect(element("#selection-message").textContent).toContain("63");
      button("#remove-cover").click();
      expect(button("#capture").disabled).toBe(false);
      expect(element("#selection-message").hidden).toBe(true);
      expect(sessions).toEqual([]);
    });

    it("leaves an unsent review alone when returning from another tab", async () => {
      const status = vi.fn(() => response([]));
      await reviewedModel(["19"], 3, status);
      changeVisibility(true);
      changeVisibility(false);
      await settle();
      expect(status).toHaveBeenCalledTimes(1);
      expect(element("#image-count").textContent).toBe("2 of 3");
    });

    it("preserves the reviewed files when a local choice is cancelled", async () => {
      const sessions = await reviewedModel(
        ["19", "20"],
        3,
        noHistory,
        { grouping: true },
        grantLinks,
      );
      requiredElement("#candidate-list input", HTMLInputElement).click();
      const input = requiredElement("#manual-file", HTMLInputElement);
      const picker = vi.spyOn(input, "click").mockImplementation(() => {});
      button("#attach-download").click();
      expect(picker).toHaveBeenCalledOnce();
      input.dispatchEvent(new Event("cancel"));
      expect(element("#file-count").textContent).toBe("1 of 2");
      expect(element("#image-count").textContent).toBe("2 of 3");
      expect(element("#manual-file-panel").hidden).toBe(true);
      expect(sessions).toEqual([]);
    });

    it.each(["allow photos", "deselect photos"])(
      "preserves the local upload after denied photo access (%s)",
      async (nextStep) => {
        const sessions = await reviewedModel();
        const input = requiredElement("#manual-file", HTMLInputElement);
        const file = new File(["archive"], "local.zip");
        Object.defineProperty(input, "files", { value: { 0: file, item: () => file, length: 1 } });
        input.dispatchEvent(new Event("change"));
        fakeBrowser.permissions.contains = vi.fn().mockResolvedValue(false);
        fakeBrowser.permissions.request = vi.fn().mockResolvedValue(false);
        button("#capture").click();
        await vi.waitFor(() =>
          expect(element("#status").textContent).toContain("capture_permission_denied"),
        );
        expect(element("#image-count").textContent).toBe("2 of 3");
        expect(element("#manual-file-name").textContent).toBe("local.zip");
        expect(element("#status-message").textContent).toContain("Upload selected file");
        expect(element("#status-message").textContent).toContain("Images");
        expect(sessions).toEqual([]);
        if (nextStep === "allow photos") {
          fakeBrowser.permissions.request = vi.fn().mockResolvedValue(true);
        } else {
          button("#change-images").click();
          button(".gallery-toggle").click();
          button(".gallery-toggle").click();
          button("#page-done").click();
          expect(element("#image-count").textContent).toBe("0 of 3");
        }
        button("#capture").click();
        await vi.waitFor(() => expect(button("#open-inbox").hidden).toBe(false));
        expect(sessions).toMatchObject([{ files: [{ name: "local.zip" }] }]);
        if (nextStep === "allow photos")
          expect(sessions[0].gallery).toMatchObject([
            { name: "source-image-3" },
            { name: "source-image-1" },
          ]);
        else expect(sessions[0]).not.toHaveProperty("gallery");
      },
    );

    it("uses a local ZIP before any automatic download", async () => {
      const sessions = await reviewedModel();
      const input = requiredElement("#manual-file", HTMLInputElement);
      const file = new File(["archive"], "all-model-files.zip");
      Object.defineProperty(input, "files", { value: { 0: file, item: () => file, length: 1 } });
      input.dispatchEvent(new Event("change"));
      expect(element("#file-summary").hidden).toBe(true);
      expect(button("#attach-download").hidden).toBe(true);
      expect(element("#manual-file-name").textContent).toBe(file.name);
      expect(element("#image-count").textContent).toBe("2 of 3");
      expect(button("#capture").textContent).toBe("Upload selected file");
      expect(sessions).toEqual([]);
      button("#capture").click();
      await vi.waitFor(() => expect(button("#open-inbox").hidden).toBe(false));
      expect(sessions).toMatchObject([
        {
          files: [{ name: file.name }],
          gallery: [{ name: "source-image-3" }, { name: "source-image-1" }],
        },
      ]);
    });

    async function blockedReview() {
      const sessions = await reviewedModel();
      button("#capture").click();
      await vi.waitFor(() => expect(element("#manual-file-panel").hidden).toBe(false));
      expect(sessions).toEqual([]);
      return sessions;
    }

    it("attaches a downloaded file with the reviewed gallery order", async () => {
      const sessions = await blockedReview();
      expect(element("#image-summary").hidden).toBe(false);
      expect(element("#image-count").textContent).toBe("2 of 3");
      expect(element("#file-summary").hidden).toBe(true);
      const input = requiredElement("#manual-file", HTMLInputElement);
      const file = new File(["mesh"], "downloaded.stl");
      Object.defineProperty(input, "files", { value: { 0: file, item: () => file, length: 1 } });
      input.dispatchEvent(new Event("change"));
      expect(element("#status").hidden).toBe(true);
      expect(element("#import-hint").hidden).toBe(true);
      button("#capture").click();
      await vi.waitFor(() => expect(button("#open-inbox").hidden).toBe(false));
      expect(sessions).toMatchObject([
        {
          files: [{ name: file.name }],
          gallery: [{ name: "source-image-3" }, { name: "source-image-1" }],
        },
      ]);
    });

    it("replaces the gallery on a fresh automatic check", async () => {
      await blockedReview();
      button("#capture").click();
      await vi.waitFor(() => expect(element("#file-count").textContent).toBe("1 of 1"));
      expect(document.querySelectorAll(".gallery-grid")).toHaveLength(1);
      expect(element("#image-count").textContent).toBe("3 of 3");
    });

    it("opens a local file window without offering the entire listing", async () => {
      const sessions = await reviewedModel(
        ["19", "20"],
        3,
        noHistory,
        { grouping: true },
        grantLinks,
      );
      await inFileWindow("#manual-file", async () => {
        await vi.waitFor(() => expect(element("#manual-file-panel").hidden).toBe(false));
        await vi.waitFor(() => expect(element("#image-count").textContent).toBe("2 of 3"));
        expect(element("#file-summary").hidden).toBe(true);
        expect(button("#capture").textContent).toBe("Check for files again");
        expect(element("#import-hint").hidden).toBe(true);
        expect(sessions).toEqual([]);
      });
    });

    it("restores reviewed photos when a file dialog needs a separate window", async () => {
      await blockedReview();
      await inFileWindow("#manual-file", async () => {
        await vi.waitFor(() => expect(element("#manual-file-panel").hidden).toBe(false));
        await vi.waitFor(() => expect(element("#image-count").textContent).toBe("2 of 3"));
        expect(requiredElement("#page-thumb", HTMLImageElement).src).toContain("boat3.png");
        expect(element("#page").textContent).toBe("3D Benchy");
        expect(element("#source").textContent).toBe("Studio · Printables");
      });
    });

    it("preserves the reviewed selection while adding a local cover", async () => {
      const catalogue = ["19", "20"];
      const sessions = await reviewedModel(catalogue);
      requiredElement("#candidate-list input", HTMLInputElement).click();
      catalogue.splice(0, 2, "20", "19", "21");
      await inFileWindow("#capture-cover", async () => {
        await vi.waitFor(() => expect(element("#file-count").textContent).toBe("1 of 3"));
        expect(element("#candidate-list label:has(:checked)").textContent).toContain("boat-20.stl");
        expect(element("#image-count").textContent).toBe("2 of 3");
        expect(requiredElement("#page-thumb", HTMLImageElement).src).toContain("boat3.png");
        expect(sessions).toEqual([]);
      });
    });

    it("requires another choice when a reviewed file disappears", async () => {
      const catalogue = ["19"];
      const sessions = await reviewedModel(catalogue);
      catalogue[0] = "21";
      await inFileWindow("#capture-cover", async () => {
        await vi.waitFor(() => expect(element("#file-count").textContent).toBe("0 of 1"));
        expect(element("#selection-message").textContent).toContain("no longer available");
        expect(button("#capture").disabled).toBe(true);
        expect(sessions).toEqual([]);
      });
    });

    it("preserves empty choices in the cover window", async () => {
      await reviewedModel();
      requiredElement("#candidate-list input", HTMLInputElement).click();
      for (const box of document.querySelectorAll<HTMLInputElement>(".gallery-grid input:checked"))
        box.click();
      await inFileWindow("#capture-cover", async () => {
        await vi.waitFor(() => expect(element("#file-count").textContent).toBe("0 of 1"));
        expect(element("#image-count").textContent).toBe("0 of 3");
        expect(button("#capture").disabled).toBe(true);
      });
    });

    it("offers a fresh review when the cover window cannot read the listing", async () => {
      const catalogue = ["19"];
      const sessions = await reviewedModel(catalogue);
      catalogue.length = 0;
      await inFileWindow("#capture-cover", async () => {
        await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
        expect(element("#status-message").textContent).toContain("Review the files again");
        expect(button("#capture").textContent).toBe("Review files and images");
        expect(sessions).toEqual([]);
      });
    });
  });

  it("explains MakerWorld sign-in without creating an import", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "Calibration cube",
        url: "https://makerworld.com/en/models/1234-calibration-cube",
      },
    ]);
    fakeBrowser.scripting.executeScript = vi
      .fn()
      .mockResolvedValueOnce([{ result: null }])
      .mockResolvedValueOnce([{ result: { pageTitle: "Calibration cube", jsonLd: [] } }])
      .mockResolvedValueOnce([{ result: { ok: false, code: "auth_required" } }]);
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      if (url === "https://makerworld.com/api/v1/design-service/design/1234")
        return response({}, 403);
      throw new Error(`Unexpected MakerWorld capture retry: ${url}`);
    });
    vi.stubGlobal("fetch", fetchImpl);

    await import("../popup.ts");
    await settle();
    button("#capture").click();
    for (let attempt = 0; attempt < 6; attempt += 1) await settle();

    // Signing in and importing again, or attaching a downloaded file, both work.
    expect(element("#manual-file-panel").hidden).toBe(false);
    expect(element("#status-message").textContent).toBe(
      "Sign in to MakerWorld and check for files again, or attach a downloaded file here.",
    );
    expect(element("#status-code").textContent).toContain("auth_required");
    expect(fetchImpl).toHaveBeenCalledTimes(3);
    expect(fetchImpl.mock.calls.some(([url]) => url.endsWith("/api/v1/inbox"))).toBe(false);
    expect(fetchImpl.mock.calls.some(([url]) => url.endsWith("/browser-upload"))).toBe(false);
    expect(
      vi
        .mocked(fakeBrowser.scripting.executeScript)
        .mock.calls.some(
          ([details]) =>
            Array.isArray(details.args) &&
            details.args[0] &&
            typeof details.args[0] === "object" &&
            "selectedIds" in details.args[0],
        ),
    ).toBe(false);
  });

  it("presents a MakerWorld challenge as a manual recovery", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "Design Headphone Stand Swing",
        url: "https://makerworld.com/en/models/1574312-design-headphone-stand-swing-quickprint",
      },
    ]);
    fakeBrowser.scripting.executeScript = vi
      .fn()
      .mockResolvedValueOnce([{ result: null }])
      .mockResolvedValueOnce([
        {
          result: { pageTitle: "Design Headphone Stand Swing", jsonLd: [] },
        },
      ])
      .mockResolvedValueOnce([
        {
          result: {
            ok: true,
            metadata: {
              fixtureVersion: "makerworld-design-service-v1",
              sourceItemId: "1574312",
              source: { title: "Design Headphone Stand Swing" },
              files: [
                {
                  id: "1656140",
                  filename: "0.24mm layer, 3 walls, 15% infill.3mf",
                  fileType: "other",
                },
              ],
            },
          },
        },
      ])
      .mockResolvedValueOnce([{ result: { ok: false, code: "challenge" } }]);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/capture-capabilities")) return response({}, 404);
        if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
        if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
        if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
        throw new Error(`Unexpected MakerWorld challenge request: ${url}`);
      }),
    );

    await import("../popup.ts");
    await settle();
    button("#capture").click();
    for (let attempt = 0; attempt < 6; attempt += 1) await settle();
    button("#capture").click();
    for (let attempt = 0; attempt < 6; attempt += 1) await settle();

    expect(element("#manual-file-panel").hidden).toBe(false);
    expect(element("#status-title").textContent?.trim()).toBe("Automatic download blocked");
    expect(element("#status-message").textContent).toBe(
      "MakerWorld is asking you to confirm you are human. Download the selected 3MF on its page, answer the check there, then attach it below.",
    );
    expect(element("#status-message").textContent).not.toContain("user_file_required");
    expect(element("#status-code").textContent).toBe("makerworld_links_failed · challenge");
    expect(element("#status-details").hidden).toBe(false);
  });

  it("stops on a changed Printables file contract and directs manual attachment without retry", async () => {
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    fakeBrowser.scripting.executeScript = vi.fn().mockResolvedValue([
      {
        result: {
          pageTitle: "Changed Printables page",
          jsonLd: [
            JSON.stringify({
              name: "Changed model",
              distribution: [{ download: "https://media.printables.com/files/unsupported.3mf" }],
            }),
          ],
        },
      },
    ]);
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      throw new Error(`Unexpected capture retry: ${url}`);
    });
    vi.stubGlobal("fetch", fetchImpl);

    await import("../popup.ts");
    await settle();
    button("#capture").click();
    for (let attempt = 0; attempt < 4; attempt += 1) await settle();

    expect(element("#status").textContent).toContain("attach it here");
    expect(fetchImpl).toHaveBeenCalledTimes(4);
    expect(element("#candidate-panel").hidden).toBe(true);
  });

  it("uploads only the selected Thingiverse files through durable slots", async () => {
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "Whistle",
        url: "https://www.thingiverse.com/thing:763622/files",
      },
    ]);
    fakeBrowser.scripting.executeScript = vi.fn(async (details) =>
      details.func?.name === "requestThingiverseFilesInMainWorld"
        ? [
            {
              frameId: 0,
              result: {
                ok: true,
                files: [
                  {
                    id: "991001",
                    filename: "whistle.stl",
                    fileType: "stl",
                    url: "https://www.thingiverse.com/download:991001",
                  },
                  {
                    id: "991002",
                    filename: "whistle-large.stl",
                    fileType: "stl",
                    url: "https://www.thingiverse.com/download:991002",
                  },
                ],
              },
            },
          ]
        : [
            {
              frameId: 0,
              result: {
                pageTitle: "Whistle",
                jsonLd: [JSON.stringify({ name: "Whistle", author: "Ada" })],
              },
            },
          ],
    );
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    const fetchImpl = vi.fn(async (url: string, options: RequestInit = {}) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      if (url === "https://www.thingiverse.com/download:991001") {
        const file = new Response("mesh", {
          status: 200,
          headers: { "Content-Length": "4", "Content-Type": "model/stl" },
        });
        Object.defineProperty(file, "url", {
          configurable: true,
          value: "https://cdn.thingiverse.com/assets/991001/whistle.stl",
        });
        return file;
      }
      if (url.endsWith("/capture-upload-slots")) {
        const body = JSON.parse(stringBody(options));
        return response(
          {
            item: { id: 61 },
            slots: [
              {
                id: "slot-thingiverse",
                role: "file",
                source_file_id: "thingiverse:763622:file:991001",
                filename: "whistle.stl",
                media_type: "model/stl",
                size_bytes: 4,
                sha256: body.files[0].sha256,
              },
            ],
          },
          201,
        );
      }
      if (url.endsWith("/capture-upload-slots/slot-thingiverse")) {
        return new Response(null, { status: 204 });
      }
      if (url.endsWith("/capture-upload-finalize")) return response({ id: 61, state: "ready" });
      throw new Error(`Unexpected Thingiverse URL retry: ${url}`);
    });
    vi.stubGlobal("fetch", fetchImpl);

    await import("../popup.ts");
    for (let attempt = 0; attempt < 6; attempt += 1) await settle();
    expect(button("#capture").disabled).toBe(false);
    button("#capture").click();
    for (let attempt = 0; attempt < 6; attempt += 1) await settle();

    expect(button("#capture").disabled).toBe(false);
    expect(element("#status").hidden).toBe(true);
    expect(fetchImpl.mock.calls.some(([url]) => url.includes("/api/v1/inbox"))).toBe(false);
    expect(element("#candidate-panel").hidden).toBe(false);
    expect(element("#candidate-panel legend").textContent).toBe("Select Thingiverse files");
    const checkboxes = [...document.querySelectorAll<HTMLInputElement>("#candidate-list input")];
    expect(checkboxes).toHaveLength(2);
    expect(checkboxes[1].checked).toBe(true);
    checkboxes[1].click();
    button("#capture").click();
    for (let attempt = 0; attempt < 8; attempt += 1) await settle();

    const createCall = fetchImpl.mock.calls.find(([url]) => url.endsWith("/capture-upload-slots"));
    if (createCall === undefined || createCall[1] === undefined) {
      throw new Error(
        `Missing Thingiverse slot request: ${fetchImpl.mock.calls.map(([url]) => url).join(", ")}; status=${element("#status").textContent}`,
      );
    }
    expect(JSON.parse(stringBody(createCall[1]))).toMatchObject({
      capture_source: { provider: "thingiverse", source_item_id: "763622" },
      files: [{ id: "thingiverse:763622:file:991001", filename: "whistle.stl", size_bytes: 4 }],
    });
    expect(fetchImpl).not.toHaveBeenCalledWith(
      "https://www.thingiverse.com/download:991002",
      expect.anything(),
    );
    expect(element("#status").textContent).toContain("Sent to Pending Imports");
  });

  it("offers manual Thingiverse attachment when file links are unavailable", async () => {
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "Cable Mount",
        url: "https://www.thingiverse.com/thing:7401604/files",
      },
    ]);
    fakeBrowser.scripting.executeScript = vi.fn(async (details) =>
      details.func?.name === "requestThingiverseFilesInMainWorld"
        ? [{ frameId: 0, result: { ok: false, code: "contract_changed" } }]
        : [
            {
              frameId: 0,
              result: {
                pageTitle: "Cable Mount",
                jsonLd: [JSON.stringify({ name: "Cable Mount", author: "INFINITY_D" })],
              },
            },
          ],
    );
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/capture-capabilities")) return response({}, 404);
        if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
        if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
        if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
        throw new Error(`Unexpected Thingiverse request: ${url}`);
      }),
    );

    await import("../popup.ts");
    for (let attempt = 0; attempt < 6; attempt += 1) await settle();
    expect(button("#capture").disabled).toBe(false);
    button("#capture").click();
    for (let attempt = 0; attempt < 12; attempt += 1) await settle();

    expect(fakeBrowser.scripting.executeScript).toHaveBeenCalledTimes(3);
    expect(button("#capture").disabled).toBe(false);
    expect(element("#manual-file-panel").hidden).toBe(false);
    expect(element("#import-hint").textContent).toBe("Automatic download was unavailable.");
    expect(element("#status").textContent).toContain(
      "Thingiverse returned file information PrintStash could not safely use",
    );
    expect(element("#status-code").textContent).toContain(
      "thingiverse_links_failed · contract_changed",
    );
  });

  it("shows a safe diagnostic when Thingiverse omits its file list", async () => {
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "Thingiverse - The community for Open Hardware",
        url: "https://www.thingiverse.com/thing:7398551/files",
      },
    ]);
    fakeBrowser.scripting.executeScript = vi.fn(async (details) =>
      details.func?.name === "requestThingiverseFilesInMainWorld"
        ? [
            {
              frameId: 0,
              result: { ok: false, code: "contract_changed", reason: "files_missing" },
            },
          ]
        : [
            {
              frameId: 0,
              result: {
                pageTitle: "Thingiverse - The community for Open Hardware",
                jsonLd: [],
              },
            },
          ],
    );
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/capture-capabilities")) return response({}, 404);
        if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
        if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
        if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
        throw new Error(`Unexpected Thingiverse request: ${url}`);
      }),
    );

    await import("../popup.ts");
    for (let attempt = 0; attempt < 6; attempt += 1) await settle();
    button("#capture").click();
    for (let attempt = 0; attempt < 12; attempt += 1) await settle();

    expect(element("#status").textContent).toContain(
      "Thingiverse did not expose its file list. Refresh the Files page, then try again",
    );
    expect(element("#status-code").textContent).toContain(
      "thingiverse_links_failed · files_missing",
    );
  });

  it("identifies unusable Thingiverse file data without exposing provider content", async () => {
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "Black Hole Lamp by NAM_3 - Thingiverse",
        url: "https://www.thingiverse.com/thing:7398551/files",
      },
    ]);
    fakeBrowser.scripting.executeScript = vi.fn(async (details) =>
      details.func?.name === "requestThingiverseFilesInMainWorld"
        ? [
            {
              frameId: 0,
              result: { ok: false, code: "contract_changed", reason: "invalid_file_data" },
            },
          ]
        : [
            {
              frameId: 0,
              result: {
                pageTitle: "Black Hole Lamp by NAM_3 - Thingiverse",
                jsonLd: [],
              },
            },
          ],
    );
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/capture-capabilities")) return response({}, 404);
        if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
        if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
        if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
        throw new Error(`Unexpected Thingiverse request: ${url}`);
      }),
    );

    await import("../popup.ts");
    for (let attempt = 0; attempt < 6; attempt += 1) await settle();
    button("#capture").click();
    for (let attempt = 0; attempt < 12; attempt += 1) await settle();

    expect(element("#status").textContent).toContain(
      "Thingiverse returned file entries without a safe download link",
    );
    expect(element("#status-code").textContent).toContain(
      "thingiverse_links_failed · invalid_file_data",
    );
    expect(element("#status").textContent).not.toContain("private-model");
    expect(element("#status").textContent).not.toContain("secret");
  });

  it("explains a blocked Thingiverse file service without blaming the visible page", async () => {
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "Cable Mount",
        url: "https://www.thingiverse.com/thing:7401604/files",
      },
    ]);
    fakeBrowser.scripting.executeScript = vi.fn(async (details) =>
      details.func?.name === "requestThingiverseFilesInMainWorld"
        ? [{ frameId: 0, result: { ok: false, code: "challenge" } }]
        : [
            {
              frameId: 0,
              result: {
                pageTitle: "Cable Mount",
                jsonLd: [JSON.stringify({ name: "Cable Mount", author: "INFINITY_D" })],
              },
            },
          ],
    );
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/capture-capabilities")) return response({}, 404);
        if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
        if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
        if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
        throw new Error(`Unexpected Thingiverse request: ${url}`);
      }),
    );

    await import("../popup.ts");
    for (let attempt = 0; attempt < 6; attempt += 1) await settle();
    button("#capture").click();
    for (let attempt = 0; attempt < 12; attempt += 1) await settle();

    expect(element("#manual-file-panel").hidden).toBe(false);
    expect(element("#status").textContent).toContain(
      "Thingiverse blocked access to its file list. Refresh this page and try again",
    );
    expect(element("#status").textContent).not.toContain("Complete it in this tab");
  });

  describe("localized Cults listings", () => {
    async function openTranslatedModel(alternate: unknown) {
      await fakeBrowser.storage.local.set(pairedDevice);
      fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
        {
          id: 42,
          title: "Organizador・Archivo STL Gratis para Impresión 3D・Cults",
          url: "https://cults3d.com/es/modelo-3d/casa/organizador",
        },
      ]);
      fakeBrowser.scripting.executeScript = vi.fn().mockResolvedValue([{ result: alternate }]);
      const sources: string[] = [];
      vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
        const url = new URL(String(input));
        if (url.pathname.endsWith("/health"))
          return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
        if (url.pathname.endsWith("/capture-capabilities")) return response({ owner_user_id: 9 });
        if (url.pathname.endsWith("/capture-source-status")) {
          sources.push(url.searchParams.get("source_url")!);
          return response([
            { id: 14, state: "completed", completion: "complete", resulting_model_id: 34 },
          ]);
        }
        throw new Error("Unexpected request");
      });
      await import("../popup.ts");
      await settle();
      return sources;
    }

    it("finds the existing import through the English link published by Cults", async () => {
      const canonical = "https://cults3d.com/en/3d-model/home/organizador";
      const sources = await openTranslatedModel(canonical);
      expect(sources).toEqual([canonical]);
      expect(button("#open-inbox").dataset.url).toBe(pairedVault + "/models/34");
    });

    it.each([
      null,
      "https://cults3d.com/en/3d-model/home/other",
      "https://cults3d.com.attacker.test/en/3d-model/home/organizador",
      "https://cults3d.com/en/3d-model/home/organizador?token=private",
      "https://cults3d.com/en/3d-model/../home/organizador",
      "https://user@cults3d.com/en/3d-model/home/organizador",
    ])("stops a translated capture with an unverified alternate %s", async (alternate) => {
      expect(await openTranslatedModel(alternate)).toEqual([]);
      expect(button("#capture").hidden).toBe(true);
      expect(element("#unsupported-page").textContent).toContain("English");
    });
  });

  describe("manual Cults gallery", () => {
    async function openManualGallery(images: string[] | null) {
      await fakeBrowser.storage.local.set(pairedDevice);
      fakeBrowser.tabs.query = vi
        .fn()
        .mockResolvedValue([
          { id: 42, title: "Maceta", url: "https://cults3d.com/en/3d-model/home/maceta" },
        ]);
      fakeBrowser.scripting.executeScript = vi.fn(async ({ args }) => {
        if (args?.[0] === "cults") {
          if (!images) throw new Error("Gallery unavailable");
          return [{ frameId: 0, result: images }];
        }
        if (args?.[1]?.operation === "metadata")
          return [
            {
              frameId: 0,
              result: {
                ok: false,
                code: "manual_file_required",
                source: { title: "Maceta", creatorName: "Ada" },
                jsonLd: [],
              },
            },
          ];
        return [{ frameId: 0, result: null }];
      });
      const sessions: Record<string, unknown>[] = [];
      vi.stubGlobal("fetch", async (input: RequestInfo | URL, init: RequestInit = {}) => {
        const path = new URL(String(input)).pathname;
        if (path.endsWith("/health"))
          return response({ status: "ok", name: "PrintStash", capture_import_intent: true });
        if (path.endsWith("/capture-capabilities"))
          return response({
            owner_user_id: 9,
            import_intent: true,
            resumable_slots: true,
            resumable_gallery: true,
          });
        if (path.endsWith("/capture-source-status")) return response([]);
        if (path.endsWith("/capture-sessions")) {
          sessions.push(JSON.parse(stringBody(init)));
          return response({ item: { id: 90, state: "completed" }, slots: [], recoverable: false });
        }
        if (path.endsWith("/capture-status"))
          return response({ state: "completed", completion: "complete", resulting_model_id: 91 });
        throw new Error("Unexpected transfer");
      });
      await import("../popup.ts");
      await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
      button("#capture").click();
      await vi.waitFor(() => expect(element("#manual-file-panel").hidden).toBe(false));
      return sessions;
    }

    it("includes only the opted-in photo with a manually attached Cults file", async () => {
      const sessions = await openManualGallery([
        "https://images.cults3d.com/one.jpg",
        "https://images.cults3d.com/two.jpg",
      ]);
      expect(element("#image-count").textContent).toBe("0 of 2");
      expect(element("#page-thumb").hidden).toBe(true);
      button("#change-images").click();
      document.querySelectorAll<HTMLButtonElement>(".gallery-set-cover")[1].click();
      button("#page-done").click();
      expect(requiredElement("#page-thumb", HTMLImageElement).src).toContain("two.jpg");
      expect(sessions).toEqual([]);
      const input = requiredElement("#manual-file", HTMLInputElement);
      const file = new File(["archive"], "maceta.zip");
      Object.defineProperty(input, "files", { value: { 0: file, item: () => file, length: 1 } });
      input.dispatchEvent(new Event("change"));
      button("#capture").click();
      await vi.waitFor(() => expect(button("#open-inbox").hidden).toBe(false));
      expect(sessions).toMatchObject([
        { files: [{ name: "maceta.zip" }], gallery: [{ name: "source-image-2" }] },
      ]);
    });

    it("leaves the local file chooser usable when Cults photos fail to load", async () => {
      const sessions = await openManualGallery(null);
      expect(element("#image-summary").hidden).toBe(false);
      expect(element("#image-count").textContent).toBe("Unavailable");
      expect(button("#change-images").disabled).toBe(true);
      expect(requiredElement("#manual-file", HTMLInputElement).disabled).toBe(false);
      expect(sessions).toEqual([]);
    });
  });

  it("uploads a user-selected Cults file through slots, PUT, and finalize without URL capture or retry", async () => {
    fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
      {
        id: 42,
        title: "Cult cube",
        url: "https://cults3d.com/en/3d-model/art/cult-cube",
      },
    ]);
    fakeBrowser.scripting.executeScript = vi.fn().mockResolvedValue([
      {
        result: {
          pageTitle: "Cult cube",
          jsonLd: [JSON.stringify({ name: "Cult cube", author: "Ada" })],
        },
      },
    ]);
    await fakeBrowser.storage.local.set({
      vault: "https://prints.example.com",
      username: "owner",
      apiKey: "psk_vault_secret",
    });
    const fetchImpl = vi.fn(async (url: string, options: RequestInit = {}) => {
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
      if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
      if (url.endsWith("/capture-upload-slots")) {
        const body = JSON.parse(stringBody(options));
        return response(
          {
            item: { id: 62 },
            slots: [
              {
                id: "slot-cults",
                role: "file",
                source_file_id: "cult-cube:cult-cube.stl",
                filename: "cult-cube.stl",
                media_type: "model/stl",
                size_bytes: 4,
                sha256: body.files[0].sha256,
              },
            ],
          },
          201,
        );
      }
      if (url.endsWith("/capture-upload-slots/slot-cults"))
        return new Response(null, { status: 204 });
      if (url.endsWith("/capture-upload-finalize")) return response({ id: 62, state: "ready" });
      throw new Error(`Unexpected Cults URL POST/retry: ${url}`);
    });
    vi.stubGlobal("fetch", fetchImpl);

    await import("../popup.ts");
    await settle();
    button("#capture").click();
    for (let attempt = 0; attempt < 4; attempt += 1) await settle();

    expect(element("#manual-file-panel").hidden).toBe(false);
    const input = requiredElement("#manual-file", HTMLInputElement);
    const file = new File(["mesh"], "cult-cube.stl", { type: "model/stl" });
    Object.defineProperty(input, "files", {
      configurable: true,
      value: { 0: file, length: 1, item: (index: number) => (index === 0 ? file : null) },
    });
    button("#capture").click();
    for (let attempt = 0; attempt < 8; attempt += 1) await settle();

    const captureRequests = fetchImpl.mock.calls.map(([url]) => url as string);
    expect(captureRequests).toEqual([
      "https://prints.example.com/api/v1/health",
      "https://prints.example.com/api/v1/auth/login",
      "https://prints.example.com/api/v1/auth/me",
      "https://prints.example.com/api/v1/inbox/capture-upload-slots",
      "https://prints.example.com/api/v1/inbox/capture-upload-slots/slot-cults",
      "https://prints.example.com/api/v1/inbox/62/capture-upload-finalize",
    ]);
    expect(element("#status").textContent).toContain("Sent to Pending Imports");
  });

  it.each(["visible_page", "thingiverse_files", "printables_metadata"])(
    "retires the fallback after held %s metadata is cancelled",
    async (stage) => {
      fakeBrowser.tabs.query = vi.fn().mockResolvedValue([
        {
          id: 42,
          title: "Whistle",
          url:
            stage === "printables_metadata"
              ? "https://www.printables.com/model/3161-3d-benchy/files"
              : "https://www.thingiverse.com/thing:763622/files",
        },
      ]);
      let holdCapture = false;
      let releaseMetadata: (() => void) | undefined;
      let metadataSignal: AbortSignal | null | undefined;
      fakeBrowser.scripting.executeScript = vi.fn(async (details) => {
        const fileRead = details.func?.name === "requestThingiverseFilesInMainWorld";
        const visibleRead =
          Array.isArray(details.args) &&
          details.args[0] &&
          typeof details.args[0] === "object" &&
          "maxScripts" in details.args[0];
        if (
          holdCapture &&
          ((stage === "visible_page" && visibleRead) || (stage === "thingiverse_files" && fileRead))
        ) {
          await new Promise<void>((resolve) => {
            releaseMetadata = resolve;
          });
        }
        return [{ frameId: 0, result: { pageTitle: "Whistle", jsonLd: [] } }];
      });
      await fakeBrowser.storage.local.set({
        vault: "https://vault-a.example.com",
        deviceCredential: "credential-a",
      });
      const fetchImpl = vi.fn<typeof fetch>(async (input, options = {}) => {
        const url = String(input);
        if (url === "https://api.printables.com/graphql/") {
          metadataSignal = options.signal;
          return new Promise<Response>((resolve) => {
            releaseMetadata = () => resolve(response({}));
          });
        }
        if (url.endsWith("/capture-capabilities")) return response({}, 404);
        if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
        if (url.endsWith("/browser-pairings/claim"))
          return response({ credential: "credential-b" });
        throw new Error(`Unexpected request ${url}`);
      });
      vi.stubGlobal("fetch", fetchImpl);
      await import("../popup.ts");
      await vi.waitFor(() => expect(element("#connection-title").textContent).toBe("Connected"));
      holdCapture = true;
      button("#capture").click();
      await vi.waitFor(() => expect(releaseMetadata).toBeTypeOf("function"));
      button("#edit-connection").click();
      requiredElement("#vault", HTMLInputElement).value = "https://vault-b.example.com";
      requiredElement("#pairing-code", HTMLInputElement).value = "pair-b";
      button("#connect").click();
      await vi.waitFor(() =>
        expect(element("#connection-detail").textContent).toContain("vault-b.example.com"),
      );
      releaseMetadata?.();
      await settle();

      if (stage === "printables_metadata") expect(metadataSignal?.aborted).toBe(true);
      expect(element("#manual-file-panel").hidden).toBe(true);
      expect(element("#candidate-panel").hidden).toBe(true);
      expect(button("#capture").textContent).toBe("Send to PrintStash");
      expect(element("#status").textContent).toContain("Connection verified");
      expect(fetchImpl.mock.calls.some(([input]) => String(input).includes("/inbox"))).toBe(false);
    },
  );

  async function startHeldThingiverseCapture() {
    fakeBrowser.tabs.query = vi
      .fn()
      .mockResolvedValue([
        { id: 42, title: "Whistle", url: "https://www.thingiverse.com/thing:763622/files" },
      ]);
    fakeBrowser.scripting.executeScript = vi.fn(async (details) =>
      details.func?.name === "requestThingiverseFilesInMainWorld"
        ? [
            {
              frameId: 0,
              result: {
                ok: true,
                files: [
                  {
                    id: "991001",
                    filename: "whistle.stl",
                    fileType: "stl",
                    url: "https://www.thingiverse.com/download:991001",
                  },
                ],
              },
            },
          ]
        : [{ frameId: 0, result: { pageTitle: "Whistle", jsonLd: [] } }],
    );
    await fakeBrowser.storage.local.set({
      vault: "https://vault-a.example.com",
      deviceCredential: "credential-a",
    });
    const downloads: Array<{ signal: AbortSignal | null; release: (response: Response) => void }> =
      [];
    const fetchImpl = vi.fn<typeof fetch>(async (input, options = {}) => {
      const url = String(input);
      if (url.endsWith("/capture-capabilities")) return response({}, 404);
      if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
      if (url.endsWith("/browser-pairings/claim")) return response({ credential: "credential-b" });
      if (url === "https://www.thingiverse.com/download:991001") {
        return new Promise<Response>((release) => {
          downloads.push({ signal: options.signal ?? null, release });
        });
      }
      if (url.endsWith("/capture-upload-slots")) return response({ item: { id: 99 }, slots: [] });
      throw new Error(`Unexpected request ${url}`);
    });
    vi.stubGlobal("fetch", fetchImpl);
    await import("../popup.ts");
    await vi.waitFor(() => expect(element("#connection-title").textContent).toBe("Connected"));
    button("#capture").click();
    await vi.waitFor(() => expect(element("#candidate-panel").hidden).toBe(false));
    button("#capture").click();
    await vi.waitFor(() => expect(downloads).toHaveLength(1));
    const releaseDownload = (index: number) => {
      const download = downloads[index];
      if (!download) throw new Error("Download not started");
      const downloaded = new Response("mesh", {
        headers: { "Content-Length": "4", "Content-Type": "model/stl" },
      });
      Object.defineProperty(downloaded, "url", {
        value: "https://cdn.thingiverse.com/assets/991001/whistle.stl",
      });
      download.release(downloaded);
    };
    return { fetchImpl, downloads, releaseDownload };
  }

  it("retires a held provider download when switching vaults", async () => {
    const { fetchImpl, downloads, releaseDownload } = await startHeldThingiverseCapture();

    button("#edit-connection").click();
    requiredElement("#vault", HTMLInputElement).value = "https://vault-b.example.com";
    requiredElement("#pairing-code", HTMLInputElement).value = "pair-b";
    button("#connect").click();
    await vi.waitFor(async () =>
      expect((await fakeBrowser.storage.local.get("vault")).vault).toBe(
        "https://vault-b.example.com",
      ),
    );
    releaseDownload(0);
    await vi.waitFor(() => expect(button("#capture").disabled).toBe(false));
    await settle();
    expect(
      fetchImpl.mock.calls.filter(([input]) => String(input).includes("/capture-upload")),
    ).toEqual([]);
    expect(downloads[0]?.signal?.aborted).toBe(true);
    expect(element("#connection-detail").textContent).toContain("vault-b.example.com");
    expect(element("#status").textContent).not.toContain("Sent to Pending Imports");
    expect(element("#status").textContent).toContain("Connection verified");
  });

  it("preserves disconnect feedback after a retired download completes", async () => {
    const { fetchImpl, downloads, releaseDownload } = await startHeldThingiverseCapture();
    button("#edit-connection").click();
    button("#disconnect").click();
    await vi.waitFor(() => expect(element("#connection-title").textContent).toBe("Not connected"));
    releaseDownload(0);
    await settle();
    expect(downloads[0]?.signal?.aborted).toBe(true);
    expect(fetchImpl.mock.calls.some(([input]) => String(input).includes("/capture-upload"))).toBe(
      false,
    );
    expect(element("#status").textContent).toContain("Disconnected");
    expect(button("#capture").disabled).toBe(true);
  });

  it("keeps the newer capture busy after the retired download completes", async () => {
    const { fetchImpl, downloads, releaseDownload } = await startHeldThingiverseCapture();
    button("#edit-connection").click();
    requiredElement("#vault", HTMLInputElement).value = "https://vault-b.example.com";
    requiredElement("#pairing-code", HTMLInputElement).value = "pair-b";
    button("#connect").click();
    await vi.waitFor(async () =>
      expect((await fakeBrowser.storage.local.get("vault")).vault).toBe(
        "https://vault-b.example.com",
      ),
    );
    button("#capture").click();
    await vi.waitFor(() => expect(element("#candidate-panel").hidden).toBe(false));
    button("#capture").click();
    await vi.waitFor(() => expect(downloads).toHaveLength(2));
    releaseDownload(0);
    await settle();
    expect(button("#capture").disabled).toBe(true);
    expect(downloads[1]?.signal?.aborted).toBe(false);
    expect(fetchImpl.mock.calls.some(([input]) => String(input).includes("/capture-upload"))).toBe(
      false,
    );
    expect(element("#import-hint").textContent).toContain("Keep this popup open");
    button("#edit-connection").click();
    button("#disconnect").click();
    await vi.waitFor(() => expect(element("#connection-title").textContent).toBe("Not connected"));
    releaseDownload(1);
    await settle();
    expect(downloads[1]?.signal?.aborted).toBe(true);
  });

  describe("file dialogs from the toolbar popup", () => {
    const page = {
      id: 42,
      title: "Calibration cube",
      url: "https://makerworld.com/en/models/1234-calibration-cube",
    };

    async function failMakerWorldCapture(os: string) {
      await fakeBrowser.storage.local.set({
        vault: "https://prints.example.com",
        username: "owner",
        apiKey: "psk_vault_secret",
      });
      fakeBrowser.tabs.query = vi.fn().mockResolvedValue([page]);
      fakeBrowser.tabs.get = vi.fn().mockResolvedValue(page);
      fakeBrowser.runtime.getPlatformInfo = vi.fn().mockResolvedValue({ os }) as never;
      fakeBrowser.windows.create = vi.fn().mockResolvedValue({ id: 7 }) as never;
      fakeBrowser.scripting.executeScript = vi.fn(async (details: { args?: unknown[] }) => {
        const first = details.args?.[0];
        if (first && typeof first === "object" && "sourceItemId" in first)
          return [{ frameId: 0, result: { ok: false, code: "auth_required" } }];
        if (first && typeof first === "object" && "maxScripts" in first)
          return [{ frameId: 0, result: { pageTitle: page.title, jsonLd: [] } }];
        return [{ frameId: 0, result: null }];
      }) as never;
      vi.stubGlobal(
        "fetch",
        vi.fn(async (url: string) => {
          if (url.endsWith("/capture-capabilities")) return response({}, 404);
          if (url.endsWith("/health")) return response({ status: "ok", name: "PrintStash" });
          if (url.endsWith("/login")) return response({ access_token: "vault-jwt" });
          if (url.endsWith("/me")) return response({ username: "owner", is_superuser: false });
          throw new Error(`Unexpected request: ${url}`);
        }),
      );
      await import("../popup.ts");
      await settle();
      button("#capture").click();
      for (let attempt = 0; attempt < 6; attempt += 1) await settle();
      expect(element("#manual-file-panel").hidden).toBe(false);
    }

    function clickFileInput(selector: string) {
      const click = new MouseEvent("click", { cancelable: true });
      requiredElement(selector, HTMLInputElement).dispatchEvent(click);
      return click;
    }

    it("hands the attach step to a window where the file dialog cannot close it", async () => {
      const close = vi.spyOn(window, "close").mockImplementation(() => {});
      await failMakerWorldCapture("linux");
      requiredElement("#capture-tags", HTMLInputElement).value = "calibration, test";

      expect(clickFileInput("#manual-file").defaultPrevented).toBe(true);
      await settle();

      expect(fakeBrowser.windows.create).toHaveBeenCalledWith(
        expect.objectContaining({ type: "popup", url: expect.stringMatching(/\?tab=42$/) }),
      );
      expect(close).toHaveBeenCalled();
      const stored = await fakeBrowser.storage.session.get("printstash.detached-capture:v1");
      expect(stored["printstash.detached-capture:v1"]).toMatchObject({
        tabId: 42,
        pageUrl: page.url,
        tags: "calibration, test",
        manual: { kind: "publication" },
      });
    });

    it("picks a cover from a window too", async () => {
      vi.spyOn(window, "close").mockImplementation(() => {});
      await failMakerWorldCapture("mac");

      expect(clickFileInput("#capture-cover").defaultPrevented).toBe(true);
      await settle();

      expect(fakeBrowser.windows.create).toHaveBeenCalledTimes(1);
    });

    it("opens the file dialog in place where the popup stays open", async () => {
      await failMakerWorldCapture("win");

      expect(clickFileInput("#manual-file").defaultPrevented).toBe(false);
      await settle();

      expect(fakeBrowser.windows.create).not.toHaveBeenCalled();
    });

    it("continues the capture in the window bound to the same tab", async () => {
      vi.spyOn(window, "close").mockImplementation(() => {});
      await failMakerWorldCapture("linux");
      requiredElement("#capture-tags", HTMLInputElement).value = "calibration, test";
      clickFileInput("#manual-file");
      await settle();
      const windowUrl = vi.mocked(fakeBrowser.windows.create).mock.calls[0][0] as { url: string };

      vi.resetModules();
      document.documentElement.innerHTML = popupHtml;
      fakeBrowser.tabs.query = vi.fn().mockResolvedValue([{ id: 99, url: windowUrl.url }]);
      const previous = location.href;
      history.replaceState(null, "", `/popup.html${new URL(windowUrl.url).search}`);
      try {
        await import("../popup.ts");
        for (let attempt = 0; attempt < 6; attempt += 1) await settle();

        expect(fakeBrowser.tabs.get).toHaveBeenCalledWith(42);
        expect(element("#manual-file-panel").hidden).toBe(false);
        expect(element("#status-message").textContent).toBe(
          "Choose the downloaded file to attach.",
        );
        expect(requiredElement("#capture-tags", HTMLInputElement).value).toBe("calibration, test");
        // The window's own dialog opens in place.
        expect(clickFileInput("#manual-file").defaultPrevented).toBe(false);
        const input = requiredElement("#manual-file", HTMLInputElement);
        const file = new File(["mesh"], "cube.3mf");
        Object.defineProperty(input, "files", { value: { item: () => file, 0: file, length: 1 } });
        input.dispatchEvent(new Event("change"));
        expect(button("#capture").textContent).toBe("Upload selected file");
        // The hand-off restores once.
        const stored = await fakeBrowser.storage.session.get("printstash.detached-capture:v1");
        expect(stored["printstash.detached-capture:v1"]).toBeUndefined();
      } finally {
        history.replaceState(null, "", previous);
      }
    });
  });
});
