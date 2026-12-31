import { chromium } from "@playwright/test";
import { emulatorOf, openBench, type Bench } from "../harness/bench.ts";
import { clean, reset, start } from "../harness/installation.ts";
import { hireColleague } from "./colleague.ts";
import { beginJourney, type Scene } from "./journey.ts";
import type { Machine } from "./scenes.ts";

const LAUNCH = { handleSIGINT: false, handleSIGTERM: false, handleSIGHUP: false };

const benches = new Map<string, Bench>();

const leaveBench = async (home: string) => {
  await benches.get(home)?.close();
  benches.delete(home);
};

/** Installations of the harness and a real Chromium, which a signal does not close by itself. */
export const machine: Machine<Scene> = {
  prepare: async (home, from, { used, signal }) => {
    await leaveBench(home);
    const installation = await (used
      ? reset(home, { signal })
      : start(home, { signal, printer: emulatorOf(home) }));
    const bench = await openBench(installation);
    benches.set(home, bench);
    const colleague = await hireColleague(installation, bench);
    await colleague.stock(from);
    return { installation, bench, colleague, start: from };
  },
  clean: async (home) => {
    await leaveBench(home);
    await clean(home);
  },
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
