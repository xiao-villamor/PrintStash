import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { thenClose } from "./closing.ts";
import { STARTS } from "./colleague.ts";
import {
  caseOf,
  corpus,
  judgeCase,
  keep,
  knownBesides,
  publishableFindings,
  publishableSteps,
  type Kept,
  type Origin,
} from "./corpus.ts";
import { knownFindings } from "./known.ts";
import { openPlayer } from "./player.ts";
import { reduce, TIMES, type Failure, type Reduction } from "./reduce.ts";
import type { Machine } from "./scenes.ts";

type Context = { out: string; signal: AbortSignal };

const write = <Content>(file: string, content: Content) =>
  writeFileSync(file, `${JSON.stringify(content, null, 2)}\n`);

/**
 * The journey of a `result.json` that found something, or null when there is none to reduce.
 * It has no steps if that was met while the start was prepared. It is made publishable here, so
 * that what is confirmed later is exactly what is kept.
 */
export function failureIn(text: string): (Origin & Failure) | null {
  const read: Partial<Origin & Failure> | null = JSON.parse(text);
  const { commit, changed = false, seed = 0, generator } = read ?? {};
  const startState = STARTS.find((start) => start === read?.startState);
  const { sequence, discrepancies } = read ?? {};
  if (!commit || !generator || !startState || !sequence || !discrepancies?.length) return null;
  return {
    commit,
    changed,
    seed,
    generator,
    startState,
    sequence: publishableSteps(sequence),
    discrepancies: publishableFindings(discrepancies),
  };
}

function codeOf(code: Outcome["code"], unclosed: string[]): Outcome["code"] {
  for (const reason of unclosed) console.error(reason);
  return unclosed.length && !code ? 2 : code;
}

/** The exit code and the claim of a reduction. The code is 0 only when a case was confirmed. */
export type Outcome = { code: 0 | 1 | 2; message: string };

/** What a reduction claims, and whether it was kept as a case. */
export function outcomeOf(reduction: Reduction, stored: Kept | null): Outcome {
  const { attempts, end } = reduction;
  const after = `after ${attempts} attempts`;
  if (end === "no verdict") return { code: 2, message: `no verdict ${after}: ${reduction.reason}` };
  if (end === "unstable")
    return { code: 1, message: `unstable ${reduction.shown}/${TIMES}, so it was not reduced` };
  const { minimal, shown, finished } = reduction;
  const { length } = minimal.sequence;
  const steps = length
    ? `${length} ${length === 1 ? "step" : "steps"}`
    : "no steps, because preparing the start is enough";
  if (shown < TIMES)
    return { code: 1, message: `unstable ${shown}/${TIMES} once reduced to ${steps} ${after}` };
  const claim = finished
    ? "leaving out each other step, pair of steps, file or trouble was tried and did not show it"
    : "not everything could be tried";
  const message = `reduced to ${steps} ${after}, shown ${shown}/${TIMES} in new installations: ${claim}`;
  if (stored && !stored.added && stored.kept.status === "fixed")
    return { code: 1, message: `${message}. ${stored.kept.id} is marked as fixed and is back` };
  return { code: 0, message };
}

/**
 * Reduce the failure of a result, confirm it and keep it as a case.
 *
 * `out` receives `reduction.json`, and `other-N.json` for each failure of another kind that was
 * met on the way. Those are results too, and can be replayed or reduced in the same way.
 */
export async function reduceResult<Scene>(
  machine: Machine<Scene>,
  found: Origin & Failure,
  {
    out,
    signal,
    budget,
    source,
  }: Context & { budget: number; source: Pick<Origin, "commit" | "changed"> },
): Promise<number> {
  const { startState } = found;
  const known = knownBesides(knownFindings(), found);
  const player = await openPlayer(machine, { out, always: startState, signal });
  const begun = performance.now();
  let attempts = 0;
  const work = () =>
    reduce(found, {
      play: async (sequence, where) => {
        const wanted = { sequence, startState, known };
        const started = performance.now();
        const attempt = await (where === "new" ? player.playNew(wanted) : player.play(wanted));
        attempts += 1;
        console.log(
          `attempt ${attempts}, ${sequence.length} steps, ${where}: ${attempt.end} (${Math.round((performance.now() - started) / 1000)} s)`,
        );
        return attempt;
      },
      msLeft: () => budget - (performance.now() - begun),
    });
  const { result: reduction, unclosed } = await thenClose(work, [player.close]);
  const ms = Math.round(performance.now() - begun);
  const stored =
    reduction.end === "reduced" && reduction.shown === TIMES
      ? keep(caseOf(found, { ...reduction, original: found }))
      : null;
  const { code, message } = outcomeOf(reduction, stored);
  const { commit, changed, seed, generator } = found;
  const files = reduction.others.map(({ sequence, discrepancies }, at) => {
    const file = `other-${at + 1}.json`;
    const origin = { commit, changed, seed, generator, startState };
    write(join(out, file), { ...origin, verdict: "discrepancy", sequence, discrepancies });
    return file;
  });
  const minimal = reduction.end === "reduced" ? reduction.minimal : null;
  write(join(out, "reduction.json"), {
    ...source,
    end: reduction.end,
    message,
    ms,
    attempts: reduction.attempts,
    inconclusive: reduction.inconclusive,
    steps: { before: found.sequence.length, after: minimal?.sequence.length ?? null },
    minimal: minimal?.sequence ?? null,
    discrepancies: minimal?.discrepancies ?? [],
    kept: stored?.kept.id ?? null,
    others: files,
    unclosed,
  });
  console.log(`${message} (${Math.round(ms / 1000)} s)`);
  for (const step of minimal?.sequence ?? []) console.log(JSON.stringify(step));
  if (stored) console.log(`${stored.added ? "kept" : "already kept"} as ${stored.kept.id}`);
  for (const file of files) console.log(`another failure was met: ${file}`);
  return codeOf(code, unclosed);
}

/** Repeat every kept case and require each one to behave as its status says. */
export async function replayCorpus<Scene>(
  machine: Machine<Scene>,
  { out, signal }: Context,
): Promise<number> {
  const cases = corpus();
  if (!cases.length) throw new Error("The corpus is empty");
  const player = await openPlayer(machine, { out, always: null, signal });
  const begun = performance.now();
  const results: { id: string; verdict: string; detail: string }[] = [];
  const work = async () => {
    for (const one of cases) {
      const { id, startState, minimal: sequence, discrepancies } = one;
      const known = knownBesides(knownFindings(), { sequence, discrepancies });
      const result = await judgeCase(one, () => player.play({ sequence, startState, known }));
      results.push({ id, ...result });
      console.log(`${id} (${one.status}): ${result.verdict}, ${result.detail}`);
    }
  };
  const { unclosed } = await thenClose(work, [player.close]);
  const ms = Math.round(performance.now() - begun);
  const amount = (verdict: string) => results.filter((one) => one.verdict === verdict).length;
  const [right, wrong] = [amount("as expected"), amount("wrong")];
  write(join(out, "corpus.json"), { ms, cases: results.length, right, wrong, unclosed, results });
  console.log(`${right} of ${results.length} cases are as expected (${Math.round(ms / 1000)} s)`);
  if (wrong) return 1;
  return codeOf(right === results.length ? 0 : 2, unclosed);
}
