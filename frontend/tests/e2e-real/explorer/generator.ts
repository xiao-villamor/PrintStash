import type { Finding, Journey } from "./journey.ts";
import type { Offer, Step } from "./offers.ts";

/**
 * What a generator gets. It chooses among the offers of a journey and knows nothing else, so
 * all generators choose from the same steps, judged by the same observer.
 *
 * `length` is how many steps a journey may have, `tools` is where optional tools are installed
 * and `weights` says how likely each act should be before anything is known about the page.
 * `open` says whether there is time for more. `journey` plays in a new installation and
 * rethrows `Found`, so that a generator can shrink. `pick` gives the step at a fraction
 * between 0 and 1 of the weight of some offers.
 */
export type Host = {
  seed: number;
  length: number;
  tools: string;
  weights: Record<string, number>;
  open(): boolean;
  msLeft(): number;
  journey(play: (journey: Pick<Journey, "offers" | "take">) => Promise<void>): Promise<void>;
  pick(offers: Offer[], fraction: number): Step;
};

/** `counts` says whether a journey ended in what is looked for. Without it, any end does. */
export type Generator = {
  version: string;
  explore(host: Host): Promise<void>;
  counts?(found: Finding[]): boolean;
};
