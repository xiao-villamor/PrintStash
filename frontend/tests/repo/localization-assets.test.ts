/** Installation metadata and offline copy share the application's locale registry. */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { runInNewContext } from "node:vm";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createLocalizationAssets } from "../../scripts/localization-assets";
import { SUPPORTED_LOCALES, type MessageCatalog } from "@/lib/locale";
import { localeDefinitions } from "@/locales/catalogs";

describe("localization assets", () => {
  it.each(SUPPORTED_LOCALES)("provides installation metadata in %s", (locale) => {
    const assets = createLocalizationAssets();
    const manifest = JSON.parse(assets.get(`/manifest.${locale}.webmanifest`) ?? "null");
    expect(manifest).toMatchObject({
      name: "PrintStash",
      lang: locale,
      dir: localeDefinitions[locale].direction,
      description: localeDefinitions[locale].messages["shell.description"],
    });
  });
});

describe("running locale shell", () => {
  let shellListeners: AbortController | undefined;

  function startShell() {
    shellListeners = new AbortController();
    const manifest = document.createElement("link");
    manifest.rel = "manifest";
    manifest.href = "/manifest.webmanifest";
    document.head.append(manifest);
    runInNewContext(createLocalizationAssets().get("/locale-shell.js")!, {
      document,
      localStorage,
      window: {
        addEventListener: (type: string, listener: EventListener) =>
          window.addEventListener(type, listener, { signal: shellListeners?.signal }),
      },
    });
  }

  function shellState() {
    return [
      document.documentElement.lang,
      document.querySelector('link[rel="manifest"]')?.getAttribute("href"),
    ];
  }

  async function loadWithBarriers() {
    vi.resetModules();
    const locale = await import("@/lib/locale");
    const german = Promise.withResolvers<MessageCatalog>();
    const chinese = Promise.withResolvers<MessageCatalog>();
    locale.setLocaleCatalogLoader((requested) =>
      requested === "de"
        ? german.promise
        : requested === "zh-CN"
          ? chinese.promise
          : Promise.resolve(localeDefinitions[requested].messages),
    );
    return { locale, german, chinese };
  }

  afterEach(() => {
    shellListeners?.abort();
    delete document.documentElement.dataset.activeLocale;
    document.head.querySelector('link[rel="manifest"]')?.remove();
  });

  it("uses the saved locale before React starts", () => {
    localStorage.setItem("printstash.locale", "zh-CN");

    startShell();

    expect(shellState()).toEqual(["zh-CN", "/manifest.zh-CN.webmanifest"]);
  });

  it.each(SUPPORTED_LOCALES)("explains a lost connection in %s before React starts", (locale) => {
    localStorage.setItem("printstash.locale", locale);
    const html = readFileSync(resolve(import.meta.dirname, "../../index.html"), "utf8");
    const notice = new DOMParser()
      .parseFromString(html, "text/html")
      .getElementById("startup-notice")!;
    const texts = [...notice.querySelectorAll<HTMLElement>("[data-message]")];
    document.body.append(notice);

    startShell();

    const { messages } = localeDefinitions[locale];
    expect(texts.map((text) => text.textContent)).toEqual([
      messages["shell.unreachable"],
      messages["Something went wrong in this browser tab. Reload the page and try again."],
      messages["Reload page"],
    ]);
    notice.remove();
  });

  it("keeps the shell on the latest locale when an earlier catalog finishes last", async () => {
    const { locale, german, chinese } = await loadWithBarriers();
    startShell();
    await locale.activateLocale();

    locale.setLocale("de");
    locale.setLocale("zh-CN");
    chinese.resolve(localeDefinitions["zh-CN"].messages);
    await locale.ensureLocaleCatalog("zh-CN");
    expect(shellState()).toEqual(["zh-CN", "/manifest.zh-CN.webmanifest"]);

    german.resolve(localeDefinitions.de.messages);
    await locale.ensureLocaleCatalog("de");

    expect(locale.currentLocale()).toBe("zh-CN");
    expect(shellState()).toEqual(["zh-CN", "/manifest.zh-CN.webmanifest"]);
  });

  it("keeps the previous locale while a superseding catalog is pending", async () => {
    const { locale, german, chinese } = await loadWithBarriers();
    startShell();
    await locale.activateLocale();

    locale.setLocale("de");
    locale.setLocale("zh-CN");
    german.resolve(localeDefinitions.de.messages);
    await locale.ensureLocaleCatalog("de");

    expect(locale.currentLocale()).toBe("en");
    expect(shellState()).toEqual(["en", "/manifest.en.webmanifest"]);

    chinese.resolve(localeDefinitions["zh-CN"].messages);
    await locale.ensureLocaleCatalog("zh-CN");
    expect(shellState()).toEqual(["zh-CN", "/manifest.zh-CN.webmanifest"]);
  });

  it("waits for a cross-tab locale catalog before changing the shell", async () => {
    const { locale, german } = await loadWithBarriers();
    startShell();
    await locale.activateLocale();
    const stopFirst = locale.subscribeLocale(() => {});
    const stop = locale.subscribeLocale(() => {});
    stopFirst();
    try {
      localStorage.setItem("printstash.locale", "de");
      window.dispatchEvent(new StorageEvent("storage", { key: "printstash.locale" }));
      expect(shellState()).toEqual(["en", "/manifest.en.webmanifest"]);

      german.resolve(localeDefinitions.de.messages);
      await locale.ensureLocaleCatalog("de");

      expect(locale.currentLocale()).toBe("de");
      expect(shellState()).toEqual(["de", "/manifest.de.webmanifest"]);
    } finally {
      stop();
    }
  });

  it("rechecks the requested locale when it changes during startup", async () => {
    const { locale, german, chinese } = await loadWithBarriers();
    localStorage.setItem("printstash.locale", "de");
    startShell();
    const starting = locale.activateLocale();

    localStorage.setItem("printstash.locale", "zh-CN");
    german.resolve(localeDefinitions.de.messages);
    chinese.resolve(localeDefinitions["zh-CN"].messages);

    expect(await starting).toBe("zh-CN");
    expect(shellState()).toEqual(["zh-CN", "/manifest.zh-CN.webmanifest"]);
  });

  it("uses the active locale when the shell starts after React activation", async () => {
    const { locale, german } = await loadWithBarriers();
    localStorage.setItem("printstash.locale", "de");
    german.reject(new Error("offline"));
    await locale.activateLocale();

    startShell();

    expect(shellState()).toEqual(["en", "/manifest.en.webmanifest"]);
  });

  it("catches up with a storage change made before the first React subscription", async () => {
    const { locale, german } = await loadWithBarriers();
    startShell();
    await locale.activateLocale();

    localStorage.setItem("printstash.locale", "de");
    window.dispatchEvent(new StorageEvent("storage", { key: "printstash.locale" }));
    const stop = locale.subscribeLocale(() => {});
    try {
      expect(shellState()).toEqual(["en", "/manifest.en.webmanifest"]);
      german.resolve(localeDefinitions.de.messages);
      await locale.ensureLocaleCatalog("de");

      expect(locale.currentLocale()).toBe("de");
      expect(shellState()).toEqual(["de", "/manifest.de.webmanifest"]);
    } finally {
      stop();
    }
  });

  it("keeps a preloaded cross-tab locale pending until the storage event", async () => {
    const { locale, german } = await loadWithBarriers();
    startShell();
    await locale.activateLocale();
    german.resolve(localeDefinitions.de.messages);
    await locale.ensureLocaleCatalog("de");

    const stop = locale.subscribeLocale(() => {});
    try {
      localStorage.setItem("printstash.locale", "de");
      expect(locale.currentLocale()).toBe("en");
      expect(shellState()).toEqual(["en", "/manifest.en.webmanifest"]);

      window.dispatchEvent(new StorageEvent("storage", { key: "printstash.locale" }));

      expect(locale.currentLocale()).toBe("de");
      expect(shellState()).toEqual(["de", "/manifest.de.webmanifest"]);
    } finally {
      stop();
    }
  });

  it("uses the activated English fallback when a saved catalog is unavailable", async () => {
    const { locale, german } = await loadWithBarriers();
    localStorage.setItem("printstash.locale", "de");
    startShell();
    german.reject(new Error("offline"));

    await locale.activateLocale();

    expect(shellState()).toEqual(["en", "/manifest.en.webmanifest"]);
    expect(localStorage.getItem("printstash.locale")).toBe("de");
  });
});
