import type { World } from "../observer/world.ts";
import type { Act, Acts, Domain, StepOf, Trouble } from "./act.ts";
import { browsing, type BrowsingSteps } from "./browsing.ts";
import { documents } from "./documents/domain.ts";
import type { DocumentPlace, DocumentSteps } from "./documents/steps.ts";
import { library } from "./library/domain.ts";
import type { LibraryPlace, LibrarySteps } from "./library/steps.ts";
import { sets } from "./sets/domain.ts";
import type { SetPlace, SetSteps } from "./sets/steps.ts";
import { people } from "./people/domain.ts";
import type { PeoplePlace, PeopleSteps } from "./people/steps.ts";
import { printing, ROADS } from "./printing/domain.ts";
import type { PrintingPlace, PrintingSteps } from "./printing/steps.ts";

/** What a step of each act holds, over all domains. A new domain adds its own steps here. */
export type Steps = BrowsingSteps &
  LibrarySteps &
  DocumentSteps &
  SetSteps &
  PeopleSteps &
  PrintingSteps;

/** What the user has in front of them. `elsewhere` is a page without steps of its own. */
export type Place =
  | LibraryPlace
  | DocumentPlace
  | SetPlace
  | PeoplePlace
  | PrintingPlace
  | { page: "elsewhere" };

/** A step without anything going wrong around it. */
export type Bare = StepOf<Steps>;

/** One thing a user or their colleague does, as plain data that can be stored and done again. */
export type Step = (Bare | { act: "repeat" | "colleague"; step: Bare }) & { trouble?: Trouble };

/**
 * What a step depends on. `world` is what the user knows of, and `whole` is everything, which the
 * colleague knows. `serial` grows with every step, so that new names are new. `lost` is
 * the last step, if its answer was lost and the user can do it again.
 */
export type Situation = {
  world: World;
  whole: World;
  place: Place;
  tabs: number;
  back: boolean;
  forward: boolean;
  serial: number;
  lost: Step | null;
};

/** The acts of some steps, as a domain writes them. */
export type ActsOf<Own> = Acts<Own, Place, Bare>;
/** A domain with some steps, which knows the pages of all. */
export type DomainOf<Own> = Domain<Own, Place, Bare, Situation>;

/** A domain whose steps are not told from those of the others. Its acts are in `ACTS`. */
export type AnyDomain = Omit<DomainOf<Steps>, "acts">;

/** The parts of the product. A new one adds itself here, and its steps and pages above. */
export const DOMAINS: AnyDomain[] = [library, documents, sets, people, printing];

/** What a run is about: one part of the product, or all of them at once. */
export const FOCUSES = ["library", "printing", "all"] as const;
export type Focus = (typeof FOCUSES)[number];

/** Every act that a user can do, by its name. */
export const ACTS: ActsOf<Steps> = {
  ...browsing.acts,
  ...library.acts,
  ...documents.acts,
  ...sets.acts,
  ...people.acts,
  ...printing.acts,
};

/** What is known about the act of a step. */
export function actOf<Name extends keyof Steps>(
  step: StepOf<Steps, Name>,
): Act<StepOf<Steps, Name>, Place, Bare> {
  return ACTS[step.act];
}

/**
 * Whether a run about a part of the product does a step. One about printing goes through the
 * Library to what it prints and changes nothing there. The Library is left alone by the printers
 * as it is, because its starts have none.
 */
export function isWithin(focus: Focus, step: Step): boolean {
  const { act } = "step" in step ? step.step : step;
  return focus !== "printing" || act in printing.acts || act in browsing.acts || ROADS.has(act);
}
