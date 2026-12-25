/*
 * The saved theme is restored before React starts under the production CSP.
 *
 * nginx deliberately rejects inline scripts. Keeping the pre-paint bootstrap
 * external prevents a refresh from silently dropping the saved preference and
 * returning the UI to light mode.
 *
 * The same file is all that runs when the app's own code cannot be downloaded,
 * so it also owns getting the page back: wait until the server answers, reload
 * a bounded number of times and, failing that, say what happened.
 */

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { runInNewContext } from "node:vm";

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const root = resolve(import.meta.dirname, "../..");
const bootstrap = readFileSync(resolve(root, "public/theme-bootstrap.js"), "utf8");

function runBootstrap(savedTheme: string | null, prefersDark: boolean) {
  let dark = false;
  const favicon = { href: "", id: "", rel: "", type: "" };

  runInNewContext(bootstrap, {
    addEventListener() {},
    document: {
      addEventListener() {},
      documentElement: {
        classList: {
          toggle(_className: string, enabled: boolean) {
            dark = enabled;
          },
        },
      },
      createElement() {
        return favicon;
      },
      head: {
        appendChild() {},
      },
    },
    localStorage: {
      getItem(key: string) {
        return key === "printstash.theme" ? savedTheme : null;
      },
    },
    window: {
      matchMedia() {
        return { matches: prefersDark };
      },
    },
  });

  return { dark, faviconHref: favicon.href };
}

describe("theme bootstrap", () => {
  it("restores a saved dark preference", () => {
    expect(runBootstrap("dark", false)).toEqual({
      dark: true,
      faviconHref: "/icon-dark.svg?v=6",
    });
  });

  it("honours a saved light preference over a dark OS preference", () => {
    expect(runBootstrap("light", true)).toEqual({
      dark: false,
      faviconHref: "/icon-light.svg?v=6",
    });
  });

  it("loads externally before the React entrypoint", () => {
    const html = readFileSync(resolve(root, "index.html"), "utf8");
    const bootstrapTag = '<script src="/theme-bootstrap.js"></script>';
    const appTag = '<script type="module" src="/src/main.tsx"></script>';

    expect(html).toContain(bootstrapTag);
    expect(html.indexOf(bootstrapTag)).toBeLessThan(html.indexOf(appTag));
    expect(html).not.toContain('localStorage.getItem("printstash.theme")');
  });
});

describe("startup recovery", () => {
  const RELOAD_LIMIT = 3;
  const html = readFileSync(resolve(root, "index.html"), "utf8");
  const reload = vi.fn<() => void>();
  const probe = vi.fn<(url: string) => Promise<{ status: number }>>();
  let page: AbortController;
  let place: { href: string; reload: () => void };
  let storage: Pick<Storage, "getItem" | "setItem" | "removeItem">;

  const answering = async () => ({ status: 200 });
  const refusing = async () => {
    throw new TypeError("Failed to fetch");
  };

  function openPage(): void {
    page?.abort();
    page = new AbortController();
    document.body.innerHTML = new DOMParser().parseFromString(html, "text/html").body.innerHTML;
    const forThisPage = (target: EventTarget): EventTarget["addEventListener"] => {
      const add = target.addEventListener.bind(target);
      return (type, listener, options) =>
        add(type, listener, { capture: options === true, signal: page.signal });
    };
    const listenOnDocument = forThisPage(document);
    vi.spyOn(document, "addEventListener").mockImplementation(listenOnDocument);
    runInNewContext(bootstrap, {
      AbortSignal,
      Boolean,
      Date,
      Event,
      JSON,
      Math,
      addEventListener: forThisPage(window),
      dispatchEvent: (event: Event) => window.dispatchEvent(event),
      document,
      fetch: probe,
      localStorage,
      location: place,
      sessionStorage: storage,
      setTimeout: (run: () => void, delay: number) => setTimeout(run, delay),
      clearTimeout: (timer: ReturnType<typeof setTimeout>) => clearTimeout(timer),
      window,
    });
    vi.mocked(document.addEventListener).mockRestore();
  }

  const settle = () => vi.advanceTimersByTimeAsync(0);
  const notice = () => document.getElementById("startup-notice")!;
  const shownTexts = () =>
    notice().hidden
      ? []
      : [...notice().querySelectorAll<HTMLElement>("[data-state]")]
          .filter((text) => !text.hidden)
          .map((text) => text.dataset.state);

  function loseEntry(): void {
    document.querySelector('script[type="module"]')!.dispatchEvent(new Event("error"));
  }

  function throwAtStart(filename: string): void {
    window.dispatchEvent(new ErrorEvent("error", { filename }));
  }

  function rejectAtStart(reason: Error): void {
    window.dispatchEvent(Object.assign(new Event("unhandledrejection"), { reason }));
  }

  function loseChunk(): boolean {
    return !window.dispatchEvent(new Event("printstash:code-lost", { cancelable: true }));
  }

  function startApp(): void {
    document.getElementById("root")!.append(document.createElement("main"));
  }

  function setHidden(hidden: boolean): void {
    vi.spyOn(document, "hidden", "get").mockReturnValue(hidden);
    document.dispatchEvent(new Event("visibilitychange"));
  }

  async function reloadsWhile(fail: () => void, opens: number): Promise<number> {
    for (let open = 0; open < opens; open += 1) {
      openPage();
      fail();
      await vi.advanceTimersByTimeAsync(20_000);
    }
    return reload.mock.calls.length;
  }

  beforeEach(() => {
    vi.useFakeTimers();
    vi.spyOn(Math, "random").mockReturnValue(0);
    vi.stubGlobal(
      "matchMedia",
      vi.fn(() => ({ matches: false })),
    );
    sessionStorage.clear();
    storage = sessionStorage;
    reload.mockReset();
    probe.mockReset();
    probe.mockImplementation(answering);
    place = { href: "http://printstash.example/", reload };
    openPage();
  });

  afterEach(() => {
    page.abort();
    document.body.innerHTML = "";
    document.getElementById("app-favicon")?.remove();
    vi.clearAllTimers();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it.each([
    { failure: "a lost entry file", fail: loseEntry },
    {
      failure: "an app file that throws",
      fail: () => throwAtStart("http://printstash.example/assets/index-a.js"),
    },
    {
      failure: "a lost chunk in Chromium",
      fail: () =>
        rejectAtStart(new TypeError("Failed to fetch dynamically imported module: /assets/en.js")),
    },
    {
      failure: "a lost chunk in Safari",
      fail: () => rejectAtStart(new TypeError("Importing a module script failed.")),
    },
  ])("reloads after $failure", async ({ fail }) => {
    fail();
    await settle();

    expect(reload).toHaveBeenCalledOnce();
  });

  it("ignores a failure in somebody else's script", async () => {
    throwAtStart("chrome-extension://abc/injected.js");
    rejectAtStart(Object.assign(new Error("extension"), { stack: "chrome-extension://abc" }));
    await vi.advanceTimersByTimeAsync(20_000);

    expect(probe).not.toHaveBeenCalled();
    expect(reload).not.toHaveBeenCalled();
  });

  it("leaves a page that has started alone", async () => {
    startApp();
    loseEntry();
    throwAtStart("http://printstash.example/assets/index-a.js");
    await vi.advanceTimersByTimeAsync(20_000);

    expect(probe).not.toHaveBeenCalled();
    expect(reload).not.toHaveBeenCalled();
  });

  it.each([
    { answer: "refuses connections", away: refusing },
    { answer: "answers 502", away: async () => ({ status: 502 }) },
    { answer: "answers 503", away: async () => ({ status: 503 }) },
    { answer: "answers 504", away: async () => ({ status: 504 }) },
  ])("waits on the page while the server $answer", async ({ away }) => {
    probe.mockImplementation(away);
    loseEntry();
    await vi.advanceTimersByTimeAsync(60_000);
    expect(shownTexts()).toEqual(["unreachable"]);
    expect(reload).not.toHaveBeenCalled();

    probe.mockImplementation(answering);
    await vi.advanceTimersByTimeAsync(5_000);

    expect(reload).toHaveBeenCalledOnce();
  });

  it("probes at most every five seconds", async () => {
    probe.mockImplementation(refusing);
    loseEntry();
    await vi.advanceTimersByTimeAsync(7_000);
    probe.mockClear();

    await vi.advanceTimersByTimeAsync(60_000);

    expect(probe).toHaveBeenCalledTimes(12);
  });

  it("spreads tabs over half of each wait", async () => {
    vi.mocked(Math.random).mockReturnValue(1);
    probe.mockImplementation(refusing);
    loseEntry();
    await vi.advanceTimersByTimeAsync(499);
    expect(probe).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(1);

    expect(probe).toHaveBeenCalledTimes(2);
  });

  it("stops probing in a hidden tab", async () => {
    probe.mockImplementation(refusing);
    loseEntry();
    await settle();
    setHidden(true);

    await vi.advanceTimersByTimeAsync(600_000);

    expect(probe).toHaveBeenCalledOnce();
  });

  it("probes again when a hidden tab is shown", async () => {
    probe.mockImplementation(refusing);
    loseEntry();
    await settle();
    setHidden(true);
    await vi.advanceTimersByTimeAsync(600_000);
    probe.mockImplementation(answering);

    setHidden(false);
    await vi.advanceTimersByTimeAsync(1_000);

    expect(reload).toHaveBeenCalledOnce();
  });

  it("reloads once when the server answers but the file is really missing", async () => {
    expect(await reloadsWhile(loseEntry, 5)).toBe(1);
    expect(shownTexts()).toEqual(["failed"]);
  });

  it("caps reloads on a connection that keeps dropping", async () => {
    const dropThenLose = () => {
      probe.mockImplementationOnce(refusing);
      loseEntry();
    };

    expect(await reloadsWhile(dropThenLose, 6)).toBe(RELOAD_LIMIT);
    expect(shownTexts()).toEqual(["failed"]);
  });

  it("allows automatic reloads again after five minutes", async () => {
    await reloadsWhile(loseEntry, 2);
    expect(shownTexts()).toEqual(["failed"]);
    await vi.advanceTimersByTimeAsync(5 * 60_000);

    expect(await reloadsWhile(loseEntry, 1)).toBe(2);
  });

  it("never reloads by itself when the tab cannot count reloads", async () => {
    const denied = () => {
      throw new DOMException("denied", "SecurityError");
    };
    storage = { getItem: denied, setItem: denied, removeItem: denied };

    expect(await reloadsWhile(loseEntry, 2)).toBe(0);
    expect(shownTexts()).toEqual(["failed"]);
  });

  it("reloads on request after the automatic reloads are spent", async () => {
    await reloadsWhile(loseEntry, 2);
    reload.mockClear();

    notice().querySelector("button")!.click();

    expect(reload).toHaveBeenCalledOnce();
    expect(sessionStorage.length).toBe(0);
  });

  it("brings back a screen whose code was lost", async () => {
    startApp();
    probe.mockImplementationOnce(refusing);

    expect(loseChunk()).toBe(true);
    await settle();
    expect(shownTexts()).toEqual(["unreachable"]);
    await vi.advanceTimersByTimeAsync(1_000);

    expect(reload).toHaveBeenCalledOnce();
  });

  it("keeps a working page the reader moved to", async () => {
    const abandoned = vi.fn<() => void>();
    window.addEventListener("printstash:code-abandoned", abandoned, { signal: page.signal });
    startApp();
    probe.mockImplementationOnce(refusing);
    loseChunk();
    await settle();

    place.href = "http://printstash.example/printers";
    await vi.advanceTimersByTimeAsync(1_000);

    expect(reload).not.toHaveBeenCalled();
    expect(abandoned).toHaveBeenCalledOnce();
    expect(shownTexts()).toEqual([]);
  });

  it("declines a lost chunk once the reloads are spent", async () => {
    sessionStorage.setItem(
      "printstash.reloads",
      JSON.stringify({ count: RELOAD_LIMIT, at: Date.now() }),
    );
    startApp();

    expect(loseChunk()).toBe(false);
    expect(probe).not.toHaveBeenCalled();
  });

  it("explains itself in English before any language file arrives", () => {
    expect(notice().textContent.replace(/\s+/g, " ").trim()).toBe(
      "Cannot reach PrintStash. Trying again… Something went wrong in this browser tab. Reload the page and try again. Reload page",
    );
  });
});
