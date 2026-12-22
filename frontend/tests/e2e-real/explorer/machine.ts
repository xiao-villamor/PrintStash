import { chromium } from "@playwright/test";
import { clean, reset, start } from "../harness/installation.ts";
import { hireColleague } from "./colleague.ts";
import { beginJourney, type Scene } from "./journey.ts";
import type { Machine } from "./scenes.ts";

const LAUNCH = { handleSIGINT: false, handleSIGTERM: false, handleSIGHUP: false };

/** Installations of the harness and a real Chromium, which a signal does not close by itself. */
export const machine: Machine<Scene> = {
  prepare: async (home, from, { used, signal }) => {
    const installation = await (used ? reset : start)(home, { signal });
    const colleague = await hireColleague(installation);
    await colleague.stock(from);
    return { installation, colleague, start: from };
  },
  clean,
  launch: async () => {
    const browser = await chromium.launch(LAUNCH);
    return {
      version: browser.version(),
      isAlive: () => browser.isConnected(),
      begin: (scene, notes) => beginJourney(browser, scene, notes),
      close: () => browser.close(),
    };
  },
};
