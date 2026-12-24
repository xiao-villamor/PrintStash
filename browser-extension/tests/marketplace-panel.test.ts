/** The site launcher keeps transfers alive and accepts dismissal only from its own frame. */
import { fakeBrowser } from "@webext-core/fake-browser";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { marketplaceOrigin, mountMarketplacePanel } from "../marketplace-panel.ts";
import {
  LAUNCHER_CORNERS,
  LAUNCHER_VARIANTS,
  launcherPreferences,
} from "../launcher-preferences.ts";

const frameUrl = "chrome-extension://test/popup.html?panel=1";
const site = "https://www.thingiverse.com/*";
const model = "https://www.thingiverse.com/thing:763622";
const preferences = () => launcherPreferences(fakeBrowser.storage);
const host = () => document.getElementById("printstash-capture-panel")!;

function mount(url = frameUrl, page = model) {
  mountMarketplacePanel(url, preferences(), () => page);
}

beforeEach(() => fakeBrowser.reset());

afterEach(() => {
  window.dispatchEvent(new Event("pagehide"));
  document.body.replaceChildren();
  document.getElementById("printstash-capture-panel")?.remove();
});
describe("marketplace panel", () => {
  it("hides the panel with Escape while retaining the controller", () => {
    mount();
    const root = document.getElementById("printstash-capture-panel")!.shadowRoot!;
    const button = root.querySelector("button")!;
    const frame = root.querySelector("iframe")!;
    button.click();
    button.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    expect(frame.hidden).toBe(true);
    expect(frame.isConnected).toBe(true);
    expect(root.activeElement).toBe(button);
  });
  describe("when the pointer reaches the launcher", () => {
    const frame = () => host().shadowRoot!.querySelector("iframe")!;
    const launch = () => host().shadowRoot!.querySelector("button")!;
    const reach = () => launch().dispatchEvent(new MouseEvent("pointerenter"));

    it("starts loading the panel without opening it", () => {
      mount();
      expect(frame().hasAttribute("src")).toBe(false);

      reach();

      expect(frame().src).toBe(frameUrl);
      expect(frame().hidden).toBe(true);
      expect(launch().getAttribute("aria-expanded")).toBe("false");
    });

    it("opens the panel it loaded", () => {
      mount();
      reach();
      const loaded = frame();

      launch().click();

      expect(frame()).toBe(loaded);
      expect(frame().hidden).toBe(false);
    });

    it("leaves an open panel that was retired on screen", () => {
      mount();
      launch().click();
      const shown = frame();
      window.dispatchEvent(
        new MessageEvent("message", {
          data: { type: "printstash-panel-reset" },
          origin: "chrome-extension://test",
          source: shown.contentWindow,
        }),
      );

      reach();

      expect(frame()).toBe(shown);
    });
  });
  describe("on a page that stops clicks before they arrive", () => {
    const swallow = (event: Event) => event.stopPropagation();
    beforeEach(() => window.addEventListener("click", swallow, true));
    afterEach(() => window.removeEventListener("click", swallow, true));
    const nextTask = () => new Promise((resolve) => setTimeout(resolve, 0));

    function press(button: HTMLButtonElement) {
      const init = { bubbles: true, composed: true, button: 0 };
      button.dispatchEvent(new MouseEvent("pointerdown", init));
      button.dispatchEvent(new MouseEvent("pointerup", init));
      button.dispatchEvent(new MouseEvent("click", init));
    }

    it("opens from a pointer press whose click never reaches the launcher", async () => {
      mount();
      const button = host().shadowRoot!.querySelector("button")!;
      press(button);
      await nextTask();
      expect(button.getAttribute("aria-expanded")).toBe("true");
      press(button);
      await nextTask();
      expect(button.getAttribute("aria-expanded")).toBe("false");
    });

    it("opens from Enter and Space whose clicks never reach the launcher", async () => {
      mount();
      const button = host().shadowRoot!.querySelector("button")!;
      button.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
      await nextTask();
      expect(button.getAttribute("aria-expanded")).toBe("true");
      button.dispatchEvent(new KeyboardEvent("keyup", { key: " ", bubbles: true }));
      await nextTask();
      expect(button.getAttribute("aria-expanded")).toBe("false");
    });

    it("ignores a press that ends after leaving the launcher", async () => {
      mount();
      const button = host().shadowRoot!.querySelector("button")!;
      const init = { bubbles: true, composed: true, button: 0 };
      button.dispatchEvent(new MouseEvent("pointerdown", init));
      button.dispatchEvent(new MouseEvent("pointerleave", init));
      button.dispatchEvent(new MouseEvent("pointerup", init));
      await nextTask();
      expect(button.getAttribute("aria-expanded")).toBe("false");
    });
  });

  it("draws the launcher in the chosen theme", async () => {
    await preferences().setTheme("dark");
    mount();

    await vi.waitFor(() => expect(host().dataset.theme).toBe("dark"));
  });

  it("toggles once when a pointer press is followed by its click", async () => {
    mount();
    const button = host().shadowRoot!.querySelector("button")!;
    const init = { bubbles: true, composed: true, button: 0 };
    button.dispatchEvent(new MouseEvent("pointerdown", init));
    button.dispatchEvent(new MouseEvent("pointerup", init));
    button.dispatchEvent(new MouseEvent("click", init));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(button.getAttribute("aria-expanded")).toBe("true");
  });

  describe("when the tab moves to another publication", () => {
    const other = "https://www.thingiverse.com/thing:2";
    let page = model;
    const frame = () => host().shadowRoot!.querySelector("iframe")!;
    const launch = () => host().shadowRoot!.querySelector("button")!;
    const navigate = (url: string) => {
      page = url;
      window.dispatchEvent(new PopStateEvent("popstate"));
    };
    const report = (busy: boolean) =>
      window.dispatchEvent(
        new MessageEvent("message", {
          data: { type: "printstash-panel-busy", busy },
          origin: "chrome-extension://test",
          source: frame().contentWindow,
        }),
      );
    beforeEach(() => {
      page = model;
      mountMarketplacePanel(frameUrl, preferences(), () => page);
      launch().click();
    });

    it("reopens a retired panel on the same publication", () => {
      const first = frame();
      launch().click();
      window.dispatchEvent(
        new MessageEvent("message", {
          data: { type: "printstash-panel-reset" },
          origin: "chrome-extension://test",
          source: first.contentWindow,
        }),
      );
      launch().click();
      expect(first.isConnected).toBe(false);
      expect(frame().src).toBe(frameUrl);
      expect(frame().dataset.state).toBe("open");
    });

    it("ignores retirement from the page", () => {
      const first = frame();
      for (const sender of [
        { origin: "chrome-extension://test", source: window },
        { origin: new URL(model).origin, source: first.contentWindow },
      ]) {
        window.dispatchEvent(
          new MessageEvent("message", { data: { type: "printstash-panel-reset" }, ...sender }),
        );
      }
      launch().click();
      launch().click();
      expect(frame()).toBe(first);
    });

    it("closes the panel of the publication left behind", () => {
      const first = frame();
      navigate(other);
      expect(first.isConnected).toBe(false);
      expect(frame().hasAttribute("src")).toBe(false);
      expect(launch().getAttribute("aria-expanded")).toBe("false");
      launch().click();
      expect(frame().src).toBe(frameUrl);
    });

    it("keeps the panel on another page of the same publication", () => {
      const first = frame();
      navigate(`${model}/files`);
      expect(frame()).toBe(first);
      expect(first.dataset.state).toBe("open");
    });

    it("retires a previous profile", () => {
      const url = "https://makerworld.com/en/models/52226#profileId-";
      navigate(url + "58047");
      launch().click();
      const first = frame();
      navigate(url + "90123");
      expect(first.isConnected).toBe(false);
      expect(launch().getAttribute("aria-expanded")).toBe("false");
    });

    it("keeps unrelated fragment changes", () => {
      const first = frame();
      navigate(model + "#comments");
      expect(frame()).toBe(first);
    });

    it("keeps a running import on screen", () => {
      const first = frame();
      report(true);
      navigate(other);
      expect(frame()).toBe(first);
      expect(first.dataset.state).toBe("open");
    });

    it("starts fresh when a finished import's panel is reopened", () => {
      const first = frame();
      report(true);
      navigate(other);
      report(false);
      launch().click();
      launch().click();
      expect(frame()).not.toBe(first);
      expect(frame().dataset.state).toBe("open");
    });

    it("opens fresh after a move that announced no navigation", () => {
      const first = frame();
      launch().click();
      page = other;
      launch().click();
      expect(frame()).not.toBe(first);
      expect(frame().src).toBe(frameUrl);
    });
  });

  describe("while its exit animates", () => {
    function openPanel() {
      mount();
      const root = host().shadowRoot!;
      const button = root.querySelector("button")!;
      const frame = root.querySelector("iframe")!;
      // jsdom applies no stylesheet timing; give the frame the panel's exit.
      frame.style.transitionDuration = "200ms";
      button.click();
      return { button, frame };
    }

    it("stays visible but inert until the exit ends", () => {
      const { button, frame } = openPanel();
      expect(frame.dataset.state).toBe("open");
      button.click();
      expect(frame.dataset.state).toBe("closed");
      expect(frame.inert).toBe(true);
      expect(frame.hidden).toBe(false);
      expect(button.getAttribute("aria-expanded")).toBe("false");
      frame.dispatchEvent(new Event("transitionend"));
      expect(frame.hidden).toBe(true);
    });

    it("hides after the exit time when no transitionend arrives", () => {
      vi.useFakeTimers();
      try {
        const { button, frame } = openPanel();
        button.click();
        vi.advanceTimersByTime(199);
        expect(frame.hidden).toBe(false);
        vi.advanceTimersByTime(100);
        expect(frame.hidden).toBe(true);
      } finally {
        vi.useRealTimers();
      }
    });

    it("reopens from the visible pose without hiding", () => {
      vi.useFakeTimers();
      try {
        const { button, frame } = openPanel();
        button.click();
        button.click();
        vi.advanceTimersByTime(1000);
        frame.dispatchEvent(new Event("transitionend"));
        expect(frame.hidden).toBe(false);
        expect(frame.inert).toBe(false);
        expect(frame.dataset.state).toBe("open");
      } finally {
        vi.useRealTimers();
      }
    });

    it("hides at once with reduced motion", () => {
      vi.stubGlobal(
        "matchMedia",
        vi.fn((query: string) => ({ matches: query.includes("reduce") })),
      );
      try {
        const { button, frame } = openPanel();
        button.click();
        expect(frame.hidden).toBe(true);
      } finally {
        vi.unstubAllGlobals();
      }
    });
  });

  it("ignores dismissal from the marketplace window", () => {
    mount();
    const root = document.getElementById("printstash-capture-panel")!.shadowRoot!;
    root.querySelector("button")!.click();
    window.dispatchEvent(
      new MessageEvent("message", {
        source: window,
        origin: "https://makerworld.com",
        data: { type: "printstash-hide-panel" },
      }),
    );
    expect(root.querySelector("iframe")!.hidden).toBe(false);
  });

  it("keeps the same extension iframe alive while hidden", () => {
    const url = "chrome-extension://test/popup.html?panel=1";
    mount(url);
    const root = document.getElementById("printstash-capture-panel")?.shadowRoot;
    const button = root?.querySelector("button");
    const frame = root?.querySelector("iframe");
    expect(frame?.hasAttribute("src")).toBe(false);
    button?.click();
    expect(frame?.src).toBe(url);
    expect(frame?.hidden).toBe(false);
    button?.click();
    expect(frame?.hidden).toBe(true);
    expect(frame?.isConnected).toBe(true);
    button?.click();
    expect(root?.querySelector("iframe")).toBe(frame);
    expect(button?.getAttribute("aria-expanded")).toBe("true");
  });
  it("does not mount duplicate controls", () => {
    mount();
    mount();
    expect(document.querySelectorAll("#printstash-capture-panel")).toHaveLength(1);
  });
  it.each(LAUNCHER_VARIANTS)(
    "renders the %s launcher with the PrintStash mark",
    async (variant) => {
      await preferences().setVariant(variant);
      mount();

      await vi.waitFor(() => expect(host().hidden).toBe(false));
      const shell = host().shadowRoot!.querySelector<HTMLElement>(".shell")!;
      expect(shell.dataset.variant).toBe(variant);
      expect(shell.querySelector("img")?.getAttribute("src")).toBe(
        "chrome-extension://test/icon.svg",
      );
      expect(shell.querySelector("button")?.getAttribute("aria-label")).toBe(
        "Import to PrintStash",
      );
    },
  );

  it.each(LAUNCHER_CORNERS)("anchors the %s panel to its launcher shell", async (corner) => {
    await preferences().setCorner(corner);
    mount();

    await vi.waitFor(() => expect(host().hidden).toBe(false));
    const shell = host().shadowRoot!.querySelector<HTMLElement>(".shell")!;
    shell.querySelector("button")!.click();

    expect(shell.dataset.corner).toBe(corner);
    expect(shell.querySelector("iframe")!.hidden).toBe(false);
    expect(shell.querySelector("button")?.getAttribute("aria-expanded")).toBe("true");
    expect(shell.querySelector("button")?.getAttribute("aria-label")).toBe(
      "Close PrintStash panel",
    );
  });

  it("updates a mounted launcher when its preferences change", async () => {
    mount();
    const shell = host().shadowRoot!.querySelector<HTMLElement>(".shell")!;
    await vi.waitFor(() => expect(shell.dataset.variant).toBe("icon"));

    await preferences().setVariant("edge-tab");
    await preferences().setCorner("bottom-left");

    await vi.waitFor(() => expect(shell.dataset.variant).toBe("edge-tab"));
    expect(shell.dataset.corner).toBe("bottom-left");
    expect(host().hidden).toBe(false);
  });

  it("hides then restores a launcher on its current site without a reload", async () => {
    mount();
    await vi.waitFor(() => expect(host().hidden).toBe(false));

    await preferences().setSiteHidden(site, true);
    await vi.waitFor(() => expect(host().hidden).toBe(true));

    await preferences().setSiteHidden(site, false);
    await vi.waitFor(() => expect(host().hidden).toBe(false));
  });

  it("hides a mounted launcher when the global switch is off", async () => {
    mount();
    await vi.waitFor(() => expect(host().hidden).toBe(false));

    await preferences().setEnabled(false);

    await vi.waitFor(() => expect(host().hidden).toBe(true));
  });

  it("stays hidden on a supported site's home page", async () => {
    mount(frameUrl, "https://www.thingiverse.com/");
    await vi.waitFor(() =>
      expect(host().shadowRoot!.querySelector(".shell")?.getAttribute("data-variant")).toBe("icon"),
    );
    expect(host().hidden).toBe(true);
  });

  it.each([
    "https://makerworld.com.evil.test/",
    "http://makerworld.com/",
    "https://makerworld.com:8443/",
    "javascript:alert(1)",
  ])("rejects unintended site access for %s", (url) => expect(marketplaceOrigin(url)).toBeNull());
});
