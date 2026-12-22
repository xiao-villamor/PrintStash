import { direct } from "./direct.ts";
import type { Finding } from "./journey.ts";
import type { Step } from "./offers.ts";
import { failuresOf } from "./same.ts";
import { simplified, without } from "./shorter.ts";

/** A journey and what it ended in. */
export type Failure = { sequence: Step[]; discrepancies: Finding[] };

/** What came of one attempt. `taken` leaves out the steps that were no longer possible. */
export type Attempt =
  | { end: "agrees"; taken: Step[] }
  | { end: "found"; taken: Step[]; discrepancies: Finding[] }
  | { end: "inconclusive"; reason: string };

/** Do a journey in an installation that was just reset, or in one that never existed before. */
export type Play = (sequence: Step[], where: "reset" | "new") => Promise<Attempt>;

/** How often a failure must be repeated, before it is reduced and once it is. */
export const TIMES = 3;

/** `finished` is false when the time ran out with something left to try. */
export type Reduction = { attempts: number; inconclusive: string[] } & (
  | { end: "no verdict"; reason: string }
  | { end: "unstable"; shown: number }
  | {
      end: "reduced";
      failure: string;
      minimal: Failure;
      shown: number;
      finished: boolean;
      others: Failure[];
    }
);

const STEPS_TO_SIGN_IN = 2;

const keyOf = (sequence: Step[]) => JSON.stringify(sequence);

/**
 * Find the shortest journey that still ends in the same failure.
 *
 * It first repeats the original, and gives up unless it fails every time. Then it removes
 * everything about other things, groups of steps, single steps, options of a step and pairs of
 * steps until nothing more can go. The last step always stays, because the product was right
 * after the one before it. In the end it repeats the result in new installations, and goes back to a longer one if that does
 * not fail every time. A failure of another kind is never accepted, and is returned apart.
 *
 * `msLeft` limits the search. A journey is only tried if there is time to repeat it as well. If
 * nothing shorter was found by then, repeating the original in new installations takes longer
 * than that.
 */
export async function reduce(
  original: Failure,
  { play, msLeft }: { play: Play; msLeft: () => number },
): Promise<Reduction> {
  const inconclusive: string[] = [];
  const met = new Map<string, Failure>();
  const tried = new Set<string>();
  let attempts = 0;
  let pace = 0;
  let finished = true;

  const meet = (sequence: Step[], discrepancies: Finding[]) => {
    const failures = failuresOf(discrepancies, sequence);
    for (const failure of failures) {
      const before = met.get(failure);
      if (!before || before.sequence.length > sequence.length)
        met.set(failure, { sequence, discrepancies });
    }
    return failures;
  };
  const attempt = async (sequence: Step[], where: "reset" | "new"): Promise<Attempt> => {
    const once = async () => {
      const before = msLeft();
      const result = await play(sequence, where);
      attempts += 1;
      if (result.end === "inconclusive") inconclusive.push(result.reason);
      else pace = Math.max(pace, (before - msLeft()) / (result.taken.length + STEPS_TO_SIGN_IN));
      return result;
    };
    const first = await once();
    return first.end === "inconclusive" ? once() : first;
  };
  const report = () => ({ attempts, inconclusive });

  const wanted = meet(original.sequence, original.discrepancies);
  let possible = original.sequence.length;
  const repeated: (Failure & { failures: string[] })[] = [];
  for (let time = 0; time < TIMES; time += 1) {
    if (msLeft() <= 0)
      return { end: "no verdict", reason: "no time to repeat the original", ...report() };
    const result = await attempt(original.sequence, "reset");
    if (result.end === "inconclusive")
      return { end: "no verdict", reason: result.reason, ...report() };
    if (result.end === "agrees") possible = Math.min(possible, result.taken.length);
    if (result.end === "found")
      repeated.push({
        failures: meet(result.taken, result.discrepancies),
        sequence: result.taken,
        discrepancies: result.discrepancies,
      });
  }
  const showing = (failure: string) =>
    repeated.filter(({ failures }) => failures.includes(failure));
  const target = wanted.find((failure) => showing(failure).length === TIMES);
  if (target === undefined) {
    const shown = Math.max(0, ...wanted.map((failure) => showing(failure).length));
    const { length } = original.sequence;
    if (!shown && possible < length)
      return {
        end: "no verdict",
        reason: `only ${possible} of the ${length} steps are possible`,
        ...report(),
      };
    return { end: "unstable", shown, ...report() };
  }

  const [shortest] = showing(target).toSorted((a, b) => a.sequence.length - b.sequence.length);
  let current = shortest.sequence;
  const accepted: Failure[] = [shortest];
  tried.add(keyOf(current));

  const accepts = async (candidate: Step[]): Promise<boolean> => {
    if (!candidate.length || candidate.length > current.length) return false;
    if (tried.has(keyOf(candidate))) return false;
    if (msLeft() <= (TIMES + 1) * pace * (candidate.length + STEPS_TO_SIGN_IN)) {
      finished = false;
      return false;
    }
    tried.add(keyOf(candidate));
    const result = await attempt(candidate, "reset");
    if (result.end === "inconclusive") {
      finished = false;
      return false;
    }
    tried.add(keyOf(result.taken));
    if (result.end === "agrees") return false;
    if (!meet(result.taken, result.discrepancies).includes(target)) return false;
    current = result.taken;
    accepted.push({ sequence: current, discrepancies: result.discrepancies });
    return true;
  };
  const removeGroups = async () => {
    for (let size = Math.ceil((current.length - 1) / 2); size > 0; size = Math.floor(size / 2))
      for (let end = current.length - 1; end > 0; end = Math.min(end - size, current.length - 1))
        await accepts(without(current, Math.max(end - size, 0), end));
  };
  const simplify = async () => {
    for (let again = true; again;) {
      again = false;
      for (const candidate of simplified(current)) {
        again = await accepts(candidate);
        if (again) break;
      }
    }
  };
  const removePairs = async () => {
    for (let last = current.length - 2; last > 0; last -= 1)
      for (let first = last - 1; first >= 0; first -= 1)
        if (await accepts(without(without(current, last), first))) return;
  };
  for (const candidate of direct(current)) if (await accepts(candidate)) break;
  for (let before = ""; before !== keyOf(current);) {
    before = keyOf(current);
    await removeGroups();
    await simplify();
    await removePairs();
  }

  let [minimal] = accepted;
  let shown = 0;
  for (const candidate of accepted.toReversed()) {
    minimal = candidate;
    shown = 0;
    for (let time = 0; time < TIMES; time += 1) {
      const result = await attempt(candidate.sequence, "new");
      if (result.end !== "found") break;
      if (!meet(result.taken, result.discrepancies).includes(target)) break;
      minimal = { sequence: result.taken, discrepancies: result.discrepancies };
      shown += 1;
    }
    if (shown === TIMES || msLeft() <= 0) break;
  }
  const kept = failuresOf(minimal.discrepancies, minimal.sequence);
  const others = [...met].filter(([failure]) => !kept.includes(failure)).map(([, one]) => one);
  return {
    end: "reduced",
    failure: target,
    minimal,
    shown,
    finished,
    others: [...new Set(others)],
    ...report(),
  };
}
