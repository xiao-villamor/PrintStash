import type { World } from "../observer/world.ts";
import type { Act, Acts, Domain, StepOf, Trouble } from "./act.ts";
import { browsing, type BrowsingSteps } from "./browsing.ts";
import { library } from "./library/domain.ts";
import type { LibraryPlace, LibrarySteps } from "./library/steps.ts";

/** What a step of each act holds, over all domains. A new domain adds its own steps here. */
export type Steps = BrowsingSteps & LibrarySteps;

/** What the user has in front of them. `elsewhere` is a page without steps of its own. */
export type Place = LibraryPlace | { page: "elsewhere" };

/** A step without anything going wrong around it. */
export type Bare = StepOf<Steps>;

/** One thing a user or their colleague does, as plain data that can be stored and done again. */
export type Step = (Bare | { act: "repeat" | "colleague"; step: Bare }) & { trouble?: Trouble };

/**
 * What a step depends on. `serial` grows with every step, so that new names are new. `lost` is
 * the last step, if its answer was lost and the user can do it again. `isUnsure` says that an
 * answer was lost since the page was loaded, so the page may not know what is stored.
 */
export type Situation = {
  world: World;
  place: Place;
  tabs: number;
  back: boolean;
  forward: boolean;
  serial: number;
  lost: Step | null;
  isUnsure: boolean;
};

/** The acts of some steps, as a domain writes them. */
export type ActsOf<Own> = Acts<Own, Place, Bare>;
/** A domain with some steps, which knows the pages of all. */
export type DomainOf<Own> = Domain<Own, Place, Bare, Situation>;

/** A domain whose steps are not told from those of the others. Its acts are in `ACTS`. */
export type AnyDomain = Omit<DomainOf<Steps>, "acts">;

/** The parts of the product. A new one adds itself here, and its steps and pages above. */
export const DOMAINS: AnyDomain[] = [library];

/** Every act that a user can do, by its name. */
export const ACTS: ActsOf<Steps> = { ...browsing.acts, ...library.acts };

/** What is known about the act of a step. */
export function actOf<Name extends keyof Steps>(
  step: StepOf<Steps, Name>,
): Act<StepOf<Steps, Name>, Place, Bare> {
  return ACTS[step.act];
}
