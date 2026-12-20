import type { Plugin } from "vite";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { brandMarkOutline, brandMarkViewBox } from "../src/components/brand-geometry.ts";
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

/**
 * The finished print of the sign-in screen, as a still. The page places it with
 * `<use>`, so its strokes and fills follow the page's theme properties.
 */
export function oauthConsentArt(): string {
  const plate = 240;
  const step = 20;
  const layers = 4;
  const layerHeight = 10.5;
  const scale = 18;
  // AuthPrintArt's projection: plate coordinates to the isometric view.
  const raised = (height: number) => `matrix(0.75 0.39 -0.75 0.39 0 ${-height})`;
  const centred = `scale(${scale}) translate(${-brandMarkViewBox / 2} ${-brandMarkViewBox / 2})`;
  const line = 'vector-effect="non-scaling-stroke"';
  const grid = Array.from({ length: (2 * plate) / step - 1 }, (_, index) => {
    const at = (index + 1) * step - plate;
    return `M${at} ${-plate}V${plate}M${-plate} ${at}H${plate}`;
  }).join("");
  const infill = Array.from({ length: (4 * plate) / 9 }, (_, index) => {
    const at = index * 9 - 2 * plate;
    return `M${at} ${-plate}l${2 * plate} ${2 * plate}`;
  }).join("");
  const contours = Array.from({ length: layers }, (_, index) => {
    const top = index === layers - 1;
    return `<g transform="${raised((index + 1) * layerHeight)}"><path transform="${centred}" d="${brandMarkOutline}" fill="var(--art-fill)" stroke="var(--art-line)" stroke-width="1.35" stroke-opacity="${top ? 1 : 0.62}" ${line}/></g>`;
  }).join("");
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="-366 -240 732 434"><defs><clipPath id="top"><path transform="${centred}" d="${brandMarkOutline}"/></clipPath></defs><g id="print" fill="none"><path transform="${raised(0)}" d="M${-plate} ${-plate}H${plate}V${plate}H${-plate}Z${grid}" stroke="var(--art-grid)" ${line}/>${contours}<g transform="${raised(layers * layerHeight)}" clip-path="url(#top)"><path d="${infill}" stroke="var(--art-line)" stroke-opacity="0.5" ${line}/></g></g></svg>`;
}

/** Serves the static files the MCP consent page links to at fixed URLs. */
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
        } else if (pathname === "/oauth-consent-art.svg") {
          response.setHeader("Content-Type", "image/svg+xml");
          response.end(oauthConsentArt());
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
        fileName: "oauth-consent-art.svg",
        source: oauthConsentArt(),
      });
      this.emitFile({
        type: "asset",
        fileName: "oauth-consent.css",
        source: oauthConsentStylesheet(`/${inter.fileName}`),
      });
    },
  };
}
