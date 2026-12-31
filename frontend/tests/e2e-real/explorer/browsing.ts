import type { Plain, StepOf } from "./act.ts";
import type { ActsOf, Situation } from "./domains.ts";

/** What a person does to the browser and not to the product. */
export type BrowsingSteps = {
  back: Plain;
  forward: Plain;
  reload: Plain;
  "open-tab": Plain;
  "switch-tab": Plain;
  "sign-in-again": Plain;
};

const acts: ActsOf<BrowsingSteps> = {
  back: { does: "look", weight: 3, look: async (page) => void (await page.goBack()) },
  forward: { does: "look", weight: 3, look: async (page) => void (await page.goForward()) },
  reload: { does: "look", weight: 2, look: async (page) => void (await page.reload()) },
  "open-tab": { does: "look", weight: 1, look: (_page, _step, seat) => seat.openTab() },
  "switch-tab": { does: "look", weight: 4, look: (_page, _step, seat) => seat.switchTab() },
  "sign-in-again": { does: "look", weight: 1, look: (_page, _step, seat) => seat.signInAgain() },
};

/** The steps about the browser, which are possible whatever page is open. */
export const browsing = {
  acts,
  looks: ({ back, forward, tabs }: Situation): StepOf<BrowsingSteps>[] => [
    { act: "reload" },
    ...(back ? [{ act: "back" as const }] : []),
    ...(forward ? [{ act: "forward" as const }] : []),
    ...(tabs < 2 ? [{ act: "open-tab" as const }] : [{ act: "switch-tab" as const }]),
    ...(tabs < 2 ? [{ act: "sign-in-again" as const }] : []),
  ],
};
