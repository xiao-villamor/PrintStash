import { mulberry32 } from "../../../scripts/library-journey.ts";
import type { Generator } from "./generator.ts";

/** The seeded generator: each step is a weighted draw from what the user can do now. */
export const generator: Generator = {
  version: "1",
  explore: async ({ seed, length, open, journey, pick }) => {
    const next = mulberry32(seed);
    while (open()) {
      await journey(async ({ offers, take }) => {
        for (let step = 0; step < length && open(); step += 1)
          await take(pick(offers(), next() / 2 ** 32));
      });
    }
  },
};
