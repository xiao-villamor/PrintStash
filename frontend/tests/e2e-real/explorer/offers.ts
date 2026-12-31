import type { Stored } from "../observer/judge.ts";
import type { Intent, Outcome, World } from "../observer/world.ts";
import { always, type Renamed, type Trouble } from "./act.ts";
import { browsing } from "./browsing.ts";
import { barringOf, isAllowed } from "./colleague.ts";
import {
  ACTS,
  actOf,
  DOMAINS,
  type AnyDomain,
  type Bare,
  type Place,
  type Situation,
  type Step,
} from "./domains.ts";

/** A step the user could do now, and how likely it should be. */
export type Offer = { step: Step; weight: number };

const REPEAT = 25;
const COLLEAGUE = 1.5;
const TRIED = 5;

/** Every act a journey can contain, with its weight. An act with several steps shares it. */
export const WEIGHTS = {
  ...Object.fromEntries(Object.entries(ACTS).map(([name, { weight }]) => [name, weight])),
  repeat: REPEAT,
  colleague: COLLEAGUE,
};

/** How likely the act of a step is. */
export function weightOf(step: Step): number {
  if ("step" in step) return step.act === "repeat" ? REPEAT : COLLEAGUE;
  return actOf(step).weight;
}

const TROUBLE: [Trouble, number][] = [
  ["slow", 0.12],
  ["double", 0.12],
  ["answer-lost", 0.12],
  ["request-lost", 0.06],
  ["refused", 0.08],
  ["overtaken", 0.08],
];
const BARRED = 0.12;

/** What is done in a step, whoever does it and however often. */
export const doneBy = (step: Step): Bare => ("step" in step ? step.step : step);

/** Whether a step changes nothing, however it ends. */
export const isLook = (step: Step): boolean => !("step" in step) && actOf(step).does === "look";

/** The names of the acts that change nothing, however they end. */
export const LOOKS: ReadonlySet<string> = new Set(
  Object.entries(ACTS).flatMap(([name, { does }]) => (does === "look" ? [name] : [])),
);

type Risks = {
  isApart?: true;
  isRefused?: unknown;
  canDouble?: false;
  canRefuse?: false;
  overtaking?: object;
  isPersonal?: true;
  isTheirsAlone?: true;
  isAdministrators?: true;
};

const troublesOf = ({ isApart, isRefused, canDouble, canRefuse, overtaking }: Risks) =>
  TROUBLE.filter(
    ([trouble]) =>
      !isApart &&
      !(isRefused === always && trouble !== "slow") &&
      !(trouble === "double" && canDouble === false) &&
      !(trouble === "refused" && canRefuse === false) &&
      (trouble !== "overtaken" || overtaking !== undefined),
  );

const canBeBarred = ({ isApart, canRefuse, isPersonal, isTheirsAlone, isAdministrators }: Risks) =>
  !isApart && canRefuse !== false && !isPersonal && !isTheirsAlone && !isAdministrators;

const troubled = (step: Bare, weight: number, whole: World): Offer[] => {
  const act = actOf(step);
  if (act.does === "look") return [{ step, weight }];
  const isRefused = act.isRefused?.(step) ?? false;
  const usual = troublesOf(act).filter(([trouble]) => !isRefused || trouble === "slow");
  if (!isRefused && canBeBarred(act) && barringOf(step, whole)) usual.push(["barred", BARRED]);
  const rest = 1 - usual.reduce((sum, [, share]) => sum + share, 0);
  return [
    { step, weight: weight * rest },
    ...usual.map(([trouble, share]) => ({ step: { ...step, trouble }, weight: weight * share })),
  ];
};

/** The page a step leads to, if the step alone decides it. */
export function destinationOf(step: Step): Place | null {
  if ("step" in step) return null;
  const act = actOf(step);
  return act.does === "look" ? (act.leadsTo?.(step) ?? null) : null;
}

/** A name for what a step tries, whatever it is done to: the act, who does it and the trouble. */
export function trialOf(step: Step): string {
  const act = "step" in step ? `${step.act} ${step.step.act}` : step.act;
  return step.trouble ? `${act}, ${step.trouble}` : act;
}

/** Every trial there is. */
export const TRIALS: string[] = Object.entries(ACTS).flatMap(([name, act]) => {
  if (act.does === "look") return [name];
  if (act.isTheirsAlone) return [`colleague ${name}`];
  return [
    name,
    ...troublesOf(act).map(([trouble]) => `${name}, ${trouble}`),
    ...(canBeBarred(act) ? [`${name}, barred`] : []),
    ...(act.repeat ? [`repeat ${name}`] : []),
    ...(act.byColleague ? [`colleague ${name}`] : []),
  ];
});

/** What has another name after a step, whoever does it. */
export function renamedBy(step: Step): Renamed | null {
  const done = doneBy(step);
  const act = actOf(done);
  return act.does === "change" ? (act.renames?.(done) ?? null) : null;
}

const namesIn = (step: Step): string[] => {
  if ("step" in step) return namesIn(step.step);
  const renamed = renamedBy(step) && "to" in step ? [step.to ?? ""] : [];
  if ("document" in step) return [step.document, ...renamed];
  if ("set" in step) return [step.set, ...renamed];
  if ("models" in step)
    return [...step.models, ...("collections" in step ? step.collections : []), ...renamed];
  if ("printer" in step) return [step.printer];
  if ("model" in step) return [step.model, ...renamed];
  const collection = "collection" in step ? step.collection : null;
  return collection === null ? [] : [collection, ...renamed];
};

/** Whether two steps are about the same Model, collection or printer. */
export const sharesTarget = (one: Step, other: Step): boolean =>
  namesIn(one).some((name) => namesIn(other).includes(name));

const isTheirs = (step: Bare): boolean => {
  const act = actOf(step);
  return act.does === "change" && act.byColleague !== undefined;
};

const urgencyOf = ({ act }: Bare, { whole }: Situation) =>
  act === "overstep" && whole.person ? TRIED : 1;
const sumOf = (steps: Bare[], situation: Situation) =>
  steps.reduce((sum, step) => sum + urgencyOf(step, situation), 0);

function again({ lost }: Situation): Offer[] {
  if (!lost || "step" in lost) return [];
  const { trouble: _trouble, ...step } = lost;
  const act = actOf(step);
  if (act.does === "look" || !act.repeat) return [];
  return [{ step: { act: "repeat", step }, weight: REPEAT }];
}

/**
 * Every step the user could do now, in a stable order, with its weight.
 *
 * It knows only what the observer knows and which page is open. Somebody who is not an
 * administrator is offered only what they may do. The colleague is offered any
 * change except to delete what the user has open. What people try without the right to it is
 * likelier while one of them is at the browser. A generator picks one, and
 * needs to know nothing else about the product.
 */
export function offersFor(situation: Situation): Offer[] {
  const shared = (steps: Bare[]) =>
    steps.flatMap((step) => {
      const alike = steps.filter(({ act }) => act === step.act).length;
      return troubled(step, actOf(step).weight / alike, situation.whole);
    });
  const from = (steps: (domain: AnyDomain) => Bare[]) => DOMAINS.flatMap(steps);
  return [
    ...again(situation),
    ...shared([
      ...from(({ doors }) => doors(situation)),
      ...browsing.looks(situation),
      ...from(({ looks }) => looks(situation)),
    ]),
    ...shared(
      from(({ changes }) => changes(situation)).filter((step) => isAllowed(step, situation.whole)),
    ),
    ...DOMAINS.flatMap(({ theirs }) =>
      theirs(situation)
        .filter(isTheirs)
        .map((step, _, all) => ({
          step: { act: "colleague" as const, step },
          weight: (COLLEAGUE * urgencyOf(step, situation)) / sumOf(all, situation),
        })),
    ),
  ];
}

/** The offer at a fraction between 0 and 1 of the total weight. */
export function pick(offers: Offer[], fraction: number): Step {
  let left = fraction * offers.reduce((sum, { weight }) => sum + weight, 0);
  for (const { step, weight } of offers) {
    left -= weight;
    if (left < 0) return step;
  }
  const last = offers.at(-1);
  if (!last) throw new Error("There is nothing to do");
  return last.step;
}

/** What a step asks of the product, in the words of the observer. */
export function intentOf(step: Step): Intent {
  const done = doneBy(step);
  const act = actOf(done);
  if (act.does === "look" && act.enters) return { do: "come-in", ...act.enters(done) };
  if (act.does === "look" || (step.act === "colleague" && act.isPersonal)) return { do: "look" };
  return act.asks(done);
}

/** How a step ends for its user, if the product is right. */
export function outcomeOf(step: Step): Outcome {
  if (step.trouble === "refused" || step.trouble === "barred") return "refused";
  if (step.act !== "repeat") {
    const done = doneBy(step);
    const act = actOf(done);
    if (act.does === "change" && act.isRefused?.(done)) return "refused";
  }
  return step.trouble === "answer-lost" || step.trouble === "request-lost" ? "lost" : "done";
}

/** What tells one state of the installation from another, leaving names and identities out. */
export function stateOf(situation: Situation): string {
  const { place, tabs } = situation;
  return JSON.stringify([
    place.page,
    ...DOMAINS.flatMap((domain) => domain.stateOf(situation)),
    tabs,
  ]);
}

/** The page at an address, by what is stored. */
export function placeAt(address: string, stored: Stored): Place {
  const url = new URL(address);
  for (const domain of DOMAINS) {
    const place = domain.placeAt(url, stored);
    if (place) return place;
  }
  return { page: "elsewhere" };
}
