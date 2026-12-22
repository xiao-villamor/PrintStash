import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import {
  caseOf,
  corpus,
  judgeCase,
  keep,
  knownBesides,
  publishableFindings,
  saying,
  type Case,
  type Origin,
} from "./corpus.ts";
import { knownFindings } from "./known.ts";
import { openPlayer } from "./player.ts";
import { reduce, TIMES, type Failure, type Reduction } from "./reduce.ts";

type Context = { out: string; signal: AbortSignal };

const write = <Content>(file: string, content: Content) =>
  writeFileSync(file, `${JSON.stringify(content, null, 2)}\n`);

/** The journey of a `result.json` that found something, or null when there is none to reduce. */
export function failureIn(text: string): (Origin & Failure) | null {
  const read: Partial<Origin & Failure> | null = JSON.parse(text);
  const { commit, changed = false, seed = 0, generator, startState } = read ?? {};
  const { sequence, discrepancies } = read ?? {};
  if (!commit || !generator || !startState || !sequence?.length || !discrepancies?.length)
    return null;
  return { commit, changed, seed, generator, startState, sequence, discrepancies };
}

/** The exit code and the claim of a reduction. The code is 0 only when a case was confirmed. */
export type Outcome = { code: 0 | 1 | 2; message: string };

/** What a reduction claims. */
export function outcomeOf(reduction: Reduction): Outcome {
  const { attempts, end } = reduction;
  const after = `after ${attempts} attempts`;
  if (end === "no verdict") return { code: 2, message: `no verdict ${after}: ${reduction.reason}` };
  if (end === "unstable")
    return { code: 1, message: `unstable ${reduction.shown}/${TIMES}, so it was not reduced` };
  const { minimal, shown, finished } = reduction;
  const { length } = minimal.sequence;
  const steps = `${length} ${length === 1 ? "step" : "steps"}`;
  if (shown < TIMES)
    return { code: 1, message: `unstable ${shown}/${TIMES} once reduced to ${steps} ${after}` };
  const claim = finished ? "nothing more can go" : "the time ran out before everything was tried";
  return {
    code: 0,
    message: `reduced to ${steps} ${after}, shown ${shown}/${TIMES} in new installations: ${claim}`,
  };
}

/**
 * Reduce the failure of a result, confirm it and keep it as a case.
 *
 * `out` receives `reduction.json`, and `other-N.json` for each failure of another kind that was
 * met on the way. Those are results too, and can be replayed or reduced in the same way.
 */
export async function reduceResult(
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
  const player = await openPlayer(out, signal);
  const begun = performance.now();
  let attempts = 0;
  let reduction: Reduction;
  try {
    reduction = await reduce(found, {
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
  } finally {
    await player.close();
  }
  const ms = Math.round(performance.now() - begun);
  const { code, message } = outcomeOf(reduction);
  let kept: Case | null = null;
  const files: string[] = [];
  if (reduction.end === "reduced") {
    reduction.others.forEach(({ sequence, discrepancies }, at) => {
      const file = `other-${at + 1}.json`;
      files.push(file);
      const findings = publishableFindings(discrepancies);
      const { commit, changed, seed, generator } = found;
      write(join(out, file), {
        commit,
        changed,
        seed,
        generator,
        startState,
        verdict: "discrepancy",
        sequence,
        ...saying(findings),
        discrepancies: findings,
      });
    });
    if (code === 0) {
      const one = caseOf(found, { ...reduction, original: found });
      const { kept: stored, added } = keep(one);
      kept = stored;
      console.log(
        added ? `kept as ${stored.id}` : `already kept as ${stored.id}, which is ${stored.status}`,
      );
    }
  }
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
    discrepancies: publishableFindings(minimal?.discrepancies ?? []),
    kept: kept?.id ?? null,
    others: files,
  });
  console.log(`${message} (${Math.round(ms / 1000)} s)`);
  for (const step of minimal?.sequence ?? []) console.log(JSON.stringify(step));
  for (const file of files) console.log(`another failure was met: ${file}`);
  return code;
}

/** Repeat every kept case and require each one to behave as its status says. */
export async function replayCorpus({ out, signal }: Context): Promise<number> {
  const cases = corpus();
  if (!cases.length) throw new Error("The corpus is empty");
  mkdirSync(out, { recursive: true });
  const player = await openPlayer(out, signal);
  const begun = performance.now();
  const results: { id: string; verdict: string; detail: string }[] = [];
  try {
    for (const one of cases) {
      const { id, startState, minimal: sequence, discrepancies } = one;
      const known = knownBesides(knownFindings(), { sequence, discrepancies });
      const again = () => player.play({ sequence, startState, known });
      const first = await again();
      const result = judgeCase(one, first.end === "inconclusive" ? await again() : first);
      results.push({ id, ...result });
      console.log(`${id} (${one.status}): ${result.verdict}, ${result.detail}`);
    }
  } finally {
    await player.close();
  }
  const ms = Math.round(performance.now() - begun);
  const amount = (verdict: string) => results.filter((one) => one.verdict === verdict).length;
  const [right, wrong] = [amount("as expected"), amount("wrong")];
  write(join(out, "corpus.json"), { ms, cases: results.length, right, wrong, results });
  console.log(`${right} of ${results.length} cases are as expected (${Math.round(ms / 1000)} s)`);
  if (wrong) return 1;
  return right === results.length ? 0 : 2;
}
