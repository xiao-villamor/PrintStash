import type { Locator, Page } from "@playwright/test";
import type { Stored } from "../observer/judge.ts";
import type { Intent, Role, World } from "../observer/world.ts";

/**
 * What goes wrong around a step, apart from the product. `overtaken` is a colleague who changes
 * the same thing after its user opened the edit and before they save it. `barred` is one who then
 * takes away the right to save it.
 */
export type Trouble =
  | "slow"
  | "double"
  | "answer-lost"
  | "request-lost"
  | "refused"
  | "overtaken"
  | "barred";

/** What a step holds besides the name of its act, for an act that needs nothing more. */
export type Plain = Record<never, never>;

/** A step of one of some acts. `Steps` says for each act what its step holds. */
export type StepOf<Steps, Name extends keyof Steps = keyof Steps> = {
  [One in Name]: { act: One } & Steps[One];
}[Name];

/** What the Library holds when a journey begins. */
export type StartState = "empty" | "stocked" | "lived-in";

/**
 * The last thing that a user does in a step, after everything was filled in. What goes wrong
 * around the step begins just before it. `after` waits until the page says that it is done.
 * `control` is what is pressed, which tells a page that took it away from one that does not answer.
 */
export type Press = {
  press: () => Promise<void>;
  control: Pick<Locator, "count" | "isVisible" | "isDisabled">;
  after?: () => Promise<void>;
};

/** How a change is made: whether the button is pressed `twice`, and `again` after a lost answer. */
export type Manner = { twice: boolean; again: boolean };

/** The browser of the user, for steps that are about its tabs and its session. */
export type Seat = {
  openTab(): Promise<void>;
  switchTab(): Promise<void>;
  signInAgain(): Promise<void>;
  comeIn(person: string | null): Promise<void>;
};

/** A call of the public API by the colleague, which fails unless the answer is a success. */
export type Call = (
  method: string,
  path: string,
  body?: FormData | string | null,
  headers?: Record<string, string>,
) => Promise<Response>;

/**
 * What the colleague works with: the public API, and what they know to be stored. `as` asks the
 * public API with the session of somebody else.
 */
export type Desk = { call: Call; stored: Stored; as(person: string): Call };

/** A role that a step needs in a collection. Only an administrator has one at the root, null. */
export type Need = { collection: string | null; role: Role };

/** A thing that has another name after a step. A collection is named by its path. */
export type Renamed = {
  what: "model" | "collection" | "document" | "multipart set";
  from: string;
  to: string;
};

/** What a step wrote in a field of a Model. */
export type Written = { model: string; field: "description" | "collection"; values: string[] };

/**
 * What every act has. `weight` is how likely it is, and its steps share it. `fit` gives the step
 * `wanted` as it can be done now that `offer` is possible, or null. Without it, only a step that
 * is offered exactly can be done. `where` is the page where the step is done.
 */
export type Common<Step, Place> = {
  weight: number;
  fit?(offer: Step, wanted: Step): Step | null;
  where?(step: Step, before: Before): Place | null;
};

/** The names that a journey used before a step, for whoever looks for the page of a thing. */
export type Before = { listOpen: string; homeOf(name: string): string };

/**
 * An act that changes nothing, however it ends. `leadsTo` is the page that the step opens, if
 * the step alone decides it. `enters` is who is at the browser afterwards, if that changes.
 */
export type Look<Step, Place> = Common<Step, Place> & {
  does: "look";
  look(page: Page, step: Step, seat: Seat): Promise<void>;
  leadsTo?(step: Step): Place;
  enters?(step: Step): { person: string | null };
};

/**
 * An act that asks the product to change something.
 *
 * - `prepare` does everything up to the last press.
 * - `asks` is the intent, in the words of the observer. `isRefused` says that the product should
 *   refuse it because of what the step itself asks for.
 * - `changes` are the pages that show something else afterwards. `leaves` is the page that is open
 *   then, if it is not the one where the step was done.
 * - `isPersonal` is for what each user has of their own, so that the user sees nothing of what
 *   the colleague does.
 * - `canDouble` is false if pressing twice asks for something else than pressing once. `canRefuse`
 *   is false if something was changed already before the last press.
 * - `repeat` is for an act that its user can do again when no answer came. It presses once more
 *   in what is still open, or gives null if they must begin again.
 * - `overtaking` is what a colleague changes meanwhile in the same thing, for an act that can be
 *   overtaken. `byColleague` is how the colleague does the step, for an act that is theirs too.
 *   `isTheirsAlone` is for one that no page offers to the user, and `isAdministrators` for one
 *   that no page offers to anybody else, whatever their rights are.
 * - `isLive` says that an open page must show at once what the colleague did, without being
 *   loaded again.
 * - `simpler` are steps that ask for less, to shorten a journey.
 * - `makes` says that the thing that the step names did not exist before.
 */
export type Change<Step, Place, Bare> = Common<Step, Place> & {
  does: "change";
  prepare(page: Page, step: Step, manner: Manner): Promise<Press>;
  asks(step: Step): Intent;
  isRefused?(step: Step): boolean;
  changes(step: Step, world: World): Place[];
  leaves?(step: Step): Place | null;
  isPersonal?: true;
  canDouble?: false;
  canRefuse?: false;
  repeat?(page: Page): Promise<Press | null>;
  overtaking?(step: Step, world: Pick<World, "models">): Bare;
  byColleague?(desk: Desk, step: Step): Promise<void>;
  isTheirsAlone?: true;
  isAdministrators?: true;
  isLive?: true;
  simpler?(step: Step): Step[];
  renames?(step: Step): Renamed;
  writes?(step: Step): Written;
  makes?: true;
};

export type Act<Step, Place, Bare> = Look<Step, Place> | Change<Step, Place, Bare>;

/** Every act of a domain, by its name. */
export type Acts<Steps, Place, Bare> = {
  [Name in keyof Steps]: Act<StepOf<Steps, Name>, Place, Bare>;
};

/** Plain data that is compared as text. */
export type State = (string | number | boolean | null | undefined | State)[];

/**
 * A part of the product that the explorer can use. It owns its acts, its pages and what an
 * installation holds of it at the start. [domains.ts](domains.ts) lists them.
 *
 * - The offers are in a stable order, because a seed picks by position. `doors` are the steps that
 *   are possible on every page, and `theirs` is what a colleague could do now.
 * - `needs` is what a step asks of somebody who is not an administrator. There is nothing for a
 *   step of another domain.
 * - `placeAt` is the page at an address, and `wayTo` the steps that lead to a page from any other.
 *   Both give null for a page of another domain.
 * - `stateOf` tells one state from another, leaving names and identities out.
 * - `drafts` are the fields that a page opens for an edit in place, which Escape closes.
 *   `putAway` leaves what a page keeps when a change fails, so that its user can try again.
 * - `stock` fills an empty installation for a start, and `before` is what the colleague does then,
 *   watched by the observer.
 */
export type Domain<Steps, Place, Bare, Situation> = {
  acts: Acts<Steps, Place, Bare>;
  doors(situation: Situation): StepOf<Steps>[];
  looks(situation: Situation): StepOf<Steps>[];
  changes(situation: Situation): StepOf<Steps>[];
  theirs(situation: Situation): StepOf<Steps>[];
  needs(step: StepOf<Steps>, world: World): Need[];
  placeAt(address: URL, stored: Stored): Place | null;
  wayTo(place: Place, before: Before): Bare[] | null;
  stateOf(situation: Situation): State;
  drafts(page: Page): Locator[];
  putAway(page: Page): Promise<void>;
  stock(call: Call, start: StartState): Promise<void>;
  before(start: StartState): StepOf<Steps>[];
};
