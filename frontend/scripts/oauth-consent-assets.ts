import type { Plugin } from "vite";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { localeDefinitions } from "../src/locales/catalogs.ts";

const SOURCE = resolve(dirname(fileURLToPath(import.meta.url)), "../src");
const INTER = "inter-latin-wght-normal.woff2";

/** The theme block of globals.css is plain custom properties, so it stands alone. */
export function themeTokens(globals: string): string {
  const opening = "@layer base {";
  const start = globals.indexOf(opening);
  const end = globals.indexOf("\n}", start);
  if (start < 0 || end < 0) throw new Error("theme_tokens_missing: src/globals.css");
  return globals.slice(start + opening.length, end);
}

export function oauthConsentStylesheet(interUrl: string): string {
  return `@font-face {
  font-family: "Inter Variable";
  font-style: normal;
  font-display: swap;
  font-weight: 100 900;
  src: url("${interUrl}") format("woff2-variations");
}
${themeTokens(readFileSync(resolve(SOURCE, "globals.css"), "utf8"))}
${readFileSync(resolve(SOURCE, "oauth-consent.css"), "utf8")}`;
}

/**
 * Translates the server's English page to the language saved by the app. Values
 * such as the client name are untrusted: they only ever reach `textContent`.
 */
export function oauthConsentScript(): string {
  const catalogs = Object.fromEntries(
    Object.entries(localeDefinitions).map(([locale, { direction, messages }]) => [
      locale,
      {
        direction,
        messages: Object.fromEntries(
          Object.entries(messages).filter(([key]) => key.startsWith("oauth.")),
        ),
      },
    ]),
  );
  return `(() => {
    const catalogs = ${JSON.stringify(catalogs).replaceAll("<", "\\u003c")};
    let saved = "en";
    try { saved = localStorage.getItem("printstash.locale") || "en"; } catch {}
    const locale = Object.hasOwn(catalogs, saved) ? saved : "en";
    const { direction, messages } = catalogs[locale];
    document.documentElement.lang = locale;
    document.documentElement.dir = direction;
    for (const element of document.querySelectorAll("[data-message]")) {
      const text = messages[element.dataset.message];
      if (text === undefined) continue;
      const values = JSON.parse(element.dataset.messageValues ?? "{}");
      element.textContent = text.replace(/\\{(\\w+)\\}/g, (slot, name) =>
        Object.hasOwn(values, name) ? String(values[name]) : slot);
    }
    const heading = document.querySelector("h1");
    if (heading) document.title = heading.textContent + " · PrintStash";
    // A request can be answered once, so a second click would report it expired.
    const buttons = document.querySelectorAll("button");
    const setDisabled = value => { for (const button of buttons) button.disabled = value; };
    document.addEventListener("submit", () => setDisabled(true));
    window.addEventListener("pageshow", () => setDisabled(false));
  })();\n`;
}

/** Serves the two static files the MCP consent page links to at fixed URLs. */
export function oauthConsentAssets(): Plugin {
  return {
    name: "printstash-oauth-consent-assets",
    configureServer(server) {
      server.middlewares.use((request, response, next) => {
        const pathname = request.url?.split("?")[0];
        if (pathname === "/oauth-consent.js") {
          response.setHeader("Content-Type", "text/javascript");
          response.end(oauthConsentScript());
        } else if (pathname === "/oauth-consent.css") {
          response.setHeader("Content-Type", "text/css");
          response.end(
            oauthConsentStylesheet(`/node_modules/@fontsource-variable/inter/files/${INTER}`),
          );
        } else next();
      });
    },
    generateBundle(_options, bundle) {
      // The app already ships this face under a hashed name.
      const inter = Object.values(bundle).find(
        (output) => output.type === "asset" && output.names.includes(INTER),
      );
      if (!inter) throw new Error(`oauth_consent_font_missing: ${INTER}`);
      this.emitFile({ type: "asset", fileName: "oauth-consent.js", source: oauthConsentScript() });
      this.emitFile({
        type: "asset",
        fileName: "oauth-consent.css",
        source: oauthConsentStylesheet(`/${inter.fileName}`),
      });
    },
  };
}
