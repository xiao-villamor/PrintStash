/**
 * The MCP consent page is rendered by the server and finished by two generated
 * files. If they break, people approve access on an unstyled page in the wrong
 * language, or a client name they do not control is treated as markup.
 */
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  oauthConsentArt,
  oauthConsentScript,
  oauthConsentStylesheet,
  themeTokens,
} from "../../scripts/oauth-consent-assets";
import { SUPPORTED_LOCALES } from "@/lib/locale";
import { localeDefinitions } from "@/locales/catalogs";

const HOSTILE = "<img src=x onerror=alert(1)> $& {days}";
let listeners: AbortController;

function showPage(client = "Codex") {
  document.body.innerHTML = `<h1 data-message="oauth.title"></h1>
    <p data-message="oauth.unknown">Kept</p>
    <form><button data-message="oauth.allow">Allow access</button></form>`;
  document.querySelector("h1")!.dataset.messageValues = JSON.stringify({ client });
  listeners = new AbortController();
  const listen = (target: EventTarget) => (type: string, listener: EventListener) =>
    target.addEventListener(type, listener, { signal: listeners.signal });
  vi.spyOn(document, "addEventListener").mockImplementation((type, listener) =>
    EventTarget.prototype.addEventListener.call(document, type, listener, {
      signal: listeners.signal,
    }),
  );
  runInNewContext(oauthConsentScript(), {
    document,
    localStorage,
    window: { addEventListener: listen(window) },
  });
}

afterEach(() => {
  listeners?.abort();
  document.body.innerHTML = "";
  document.title = "";
  document.documentElement.lang = "en";
});

describe("oauthConsentScript", () => {
  it.each(SUPPORTED_LOCALES)("translates the page saved as %s", (locale) => {
    localStorage.setItem("printstash.locale", locale);

    showPage();

    expect(document.documentElement.lang).toBe(locale);
    expect(document.querySelector("button")?.textContent).toBe(
      localeDefinitions[locale].messages["oauth.allow"],
    );
  });

  it("uses English for a language it does not have", () => {
    localStorage.setItem("printstash.locale", "xx");

    showPage();

    expect(document.querySelector("h1")?.textContent).toBe("Codex wants access to PrintStash");
  });

  it("writes a hostile client name as text", () => {
    showPage(HOSTILE);

    expect(document.querySelector("img")).toBeNull();
    expect(document.querySelector("h1")?.textContent).toBe(`${HOSTILE} wants access to PrintStash`);
  });

  it("keeps the server's text when a message is unknown", () => {
    showPage();

    expect(document.querySelector("p")?.textContent).toBe("Kept");
  });

  it("blocks a second answer while the first is sent", () => {
    showPage();

    document.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true }));

    expect(document.querySelector("button")?.disabled).toBe(true);
  });

  it("enables the answer again when the page is restored", () => {
    showPage();
    document.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true }));

    window.dispatchEvent(new Event("pageshow"));

    expect(document.querySelector("button")?.disabled).toBe(false);
  });
});

describe("oauthConsentStylesheet", () => {
  it("defines every token the page uses", () => {
    const css = oauthConsentStylesheet("/inter.woff2");
    const page = readFileSync("src/oauth-consent.css", "utf8");
    const used = new Set([...page.matchAll(/var\((--[\w-]+)/g)].map(([, name]) => name));
    const defined = new Set([...css.matchAll(/^\s*(--[\w-]+):/gm)].map(([, name]) => name));

    expect([...used].filter((name) => !defined.has(name))).toEqual([]);
  });

  it("fails when the theme block cannot be found", () => {
    expect(() => themeTokens("body { margin: 0 }")).toThrow("theme_tokens_missing");
  });
});

describe("oauthConsentArt", () => {
  it("takes every colour from the page that shows it", () => {
    const colours = [...oauthConsentArt().matchAll(/(?:fill|stroke)="([^"]+)"/g)];

    expect(new Set(colours.map(([, colour]) => colour))).toEqual(
      new Set(["none", "var(--art-fill)", "var(--art-grid)", "var(--art-line)"]),
    );
  });
});
