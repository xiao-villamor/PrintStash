import { setTimeout as pause } from "node:timers/promises";
import { isDeepStrictEqual } from "node:util";
import { MAINTENANCE, type Work } from "./api.ts";
import { ErrorAnswered, ReadFailed, Unreachable } from "./session.ts";
import type { Evidence, Unended } from "./browser.ts";
import { storedFor } from "./people.ts";
import {
  adopt,
  compareAccess,
  comparePrinted,
  compareProblems,
  compareRefusals,
  compareReload,
  compareShown,
  compareStay,
  compareStored,
  compareTold,
  goneFrom,
  seenIn,
  type Discrepancy,
  type Printed,
  type Problem,
  type Seen,
  type Shown,
  type Stored,
  type Told,
} from "./judge.ts";
import { mayBeInVain } from "./workshop.ts";
import { compareWorkshop, outOfReach, type StoredWorkshop } from "./workshop-judge.ts";
import { advance, type Action, type Candidate, type Intent, type Outcome } from "./world.ts";

export type Judged = { printed: Printed; problems: Problem[] };

/**
 * The four outside views, and whether any of them is still about to change.
 *
 * `stored` may be `quick`, and then the bytes of a file that was read before are not read again.
 * `printing` is the part of it that is about printers, given the Models that were read.
 * `reloaded` reads the same address in a page loaded from nothing. `waiting` names what a page
 * still waits for, `derived` names the outputs of stored files that are not made yet, and
 * `activity` counts the requests that pages began. `unended` names what the open page never
 * finished since such a count: a request without an answer, or one that it makes endlessly. `endCheck` ends the
 * visit of `reloaded` and forgets what a verdict was given on. `lost` says that the browser is
 * gone, so nothing more can be read from it. `said` is what the pages told and were told so far,
 * for a report.
 */
export type Views = {
  stored(quick?: boolean): Promise<Stored>;
  printing?(models: Stored["models"]): Promise<StoredWorkshop>;
  printed(): Promise<Printed>;
  shown(): Promise<Shown>;
  reloaded(): Promise<Shown>;
  evidence(): Evidence;
  said(): string[];
  work(): Promise<Work>;
  derived(stored: Stored): Promise<string[]>;
  waiting(): string | null;
  activity(): number;
  unended(since: number): Unended | null;
  endCheck(judged: Judged | null): Promise<void>;
  lost(): boolean;
};

/**
 * `patienceMs` is how long settled views may go on disagreeing before the product is blamed.
 * `timeoutMs` is how long to wait for the installation to settle before giving up. A `quick` check
 * does not read the bytes of a file again.
 */
export type Limits = {
  patienceMs: number;
  timeoutMs: number;
  quick: boolean;
};
/**
 * What one check asks for apart from the usual. `outdated` says that somebody else changed what
 * is stored: the open page may not know it, so only a page loaded again must be right. Without
 * `reload` no page is loaded again, for a check after a step that changed nothing. `isLasting` says
 * that no patience helps against what was found, so that the verdict need not wait for it.
 * `withinMs` is for what the product does in its own time: nothing is reported before, however
 * long it stands, and the work of the installation meanwhile does not make that time longer. Until
 * then only the printers are read again, and the rest once they are right.
 */
export type Special = Partial<Limits> & {
  outdated?: boolean;
  reload?: boolean;
  isLasting?: (discrepancies: Discrepancy[]) => boolean;
  withinMs?: number;
};
type Asked = Required<Pick<Special, "outdated" | "reload">> & Pick<Limits, "quick">;
const LIMITS: Limits = { patienceMs: 5_000, timeoutMs: 60_000, quick: false };
const LASTING_MS = 1_000;
const POLL_MS = { page: 20, work: 100 };
const ANSWERS = 10;
const DELETES = new Set<Intent["do"]>(["delete", "purge", "delete-collection"]);

/** Who did an action. What a colleague deleted, the user has no reason to know. */
export type Doer = "user" | "colleague";

type Inconclusive = "unsettled" | "unreachable" | "browser-lost";

/** A page could not be read at this moment, for example because it was navigating. */
export class Unread extends Error {}

/** How long a check took, and how much of it the installation was busy with its own work. */
export type Took = { ms: number; workMs: number };

export type Verdict = Took &
  (
    | { verdict: "agrees"; judged: string[] }
    | { verdict: "disagrees"; discrepancies: Discrepancy[] }
    | { verdict: "inconclusive"; reason: Inconclusive; detail: string; unended: string | null }
  );

type Look =
  | { settled: false; idle: boolean; detail: string }
  | {
      settled: true;
      discrepancies: Discrepancy[];
      judged: string[];
      read: (Judged & Pick<Work, "failed"> & { stored: Stored }) | null;
      matching: Candidate[];
    };

const describe = ({ kind, subject, expected, found }: Discrepancy) =>
  `${kind} ${subject}: ${expected} → ${found}`;

/**
 * Judge the product from outside, one user action at a time.
 *
 * Record each action with its outcome, then ask for a verdict. Whoever chooses the actions
 * needs nothing else, and may record several before a check. Keep an action to `retry` it,
 * which must not take effect twice. Record what somebody else did as done by a `colleague`: if it
 * was refused, nobody at the page has to be told.
 *
 * Once somebody comes in at the browser, the pages are judged by what that person may see. What
 * every person is given by the public API is judged each time, whoever is at the browser.
 * After a verdict against the product, the observer takes what is stored as its new starting
 * point, so a stored defect is reported once. An inconclusive check forgets nothing: the next
 * one judges it again. It is `unended` if the page alone kept it from settling: the installation
 * had nothing to do and answered request after request, while one and the same request of the page
 * was not answered, or the page never stopped making them. `state` is what the observer holds true since the last verdict, for
 * whoever chooses the next action.
 */
export async function createObserver(views: Views, limits: Partial<Limits> = {}) {
  const usual = { ...LIMITS, ...limits };
  let candidates: Candidate[] = [];
  let outcomes: Outcome[] = [];
  let latest: Intent | null = null;
  let refused: Told[] = [];
  let doubted: Told[] = [];
  let inVain: Told[] = [];
  let heard = 0;
  let previous: Stored | null = null;
  const failures = new Set<string>();
  const seen: Seen = new Map();
  let taken: string[] = [];
  let answered: ErrorAnswered[] = [];

  const person = () => candidates[0]?.world.person ?? null;

  const compareWorlds = (stored: Stored, printed: Printed) => {
    const compared = candidates.map((candidate) => ({
      candidate,
      discrepancies: [
        ...compareStored(candidate.world, stored),
        ...comparePrinted(candidate.world.orders, printed),
      ],
    }));
    const matching = compared.filter(({ discrepancies }) => !discrepancies.length);
    const [nearest] = compared.toSorted((a, b) => a.discrepancies.length - b.discrepancies.length);
    const found = nearest.discrepancies;
    const kept = (matching.length ? matching : [nearest]).map(({ candidate }) => candidate);
    const partly = (
      kind: "half-applied" | "refused-but-changed",
      expected: string,
      parts: Discrepancy[],
    ) => [{ kind, subject: "the last actions", expected, found: parts.map(describe).join("; ") }];
    const everywhere = found.filter((one) =>
      compared.every(({ discrepancies }) =>
        discrepancies.some((other) => describe(other) === describe(one)),
      ),
    );
    const partial = found.filter((one) => !everywhere.includes(one));
    if (partial.length && outcomes.some((one) => one === "lost" || one === "doubtful")) {
      const half = partly("half-applied", "all of it or none of it", partial);
      return { matching: kept, discrepancies: [...everywhere, ...half] };
    }
    if (found.length && outcomes.length && outcomes.every((outcome) => outcome === "refused"))
      return {
        matching: kept,
        discrepancies: partly("refused-but-changed", "no change", found),
      };
    return { matching: kept, discrepancies: found };
  };

  const failedWork = ({ failed }: Work): Discrepancy[] => {
    const troubled = outcomes.some((outcome) => outcome !== "done");
    return failed
      .filter(({ id, kind }) => !failures.has(id) && (!troubled || MAINTENANCE.has(kind)))
      .map(({ kind, error }) => ({
        kind: "work-failed",
        subject: kind,
        expected: "completed",
        found: error,
      }));
  };

  const waitingFor = (work: Work) => {
    if (work.open.length) return { idle: false, detail: `work: ${work.open.join(", ")}` };
    const detail = views.waiting();
    return detail === null ? null : { idle: true, detail };
  };

  const isStaleAfterLoss = (shown: Shown) =>
    outcomes.at(-1) === "lost" &&
    previous !== null &&
    !compareShown(shown, storedFor(previous, person())).length;

  const began: Look = {
    settled: false,
    idle: true,
    detail: "the page began a request while it was read",
  };

  const look = async (ended: AbortSignal, { outdated, reload, quick }: Asked): Promise<Look> => {
    const activity = views.activity();
    const reading = async <T>(answer: Promise<T>): Promise<T> => {
      try {
        return await answer;
      } catch (error) {
        const moved = error instanceof ErrorAnswered && error.status === 404;
        if (error instanceof ErrorAnswered && !(moved && views.activity() !== activity))
          answered.push(error);
        throw error;
      }
    };
    const busy = views.waiting();
    if (busy !== null) return { settled: false, idle: true, detail: busy };
    const before = waitingFor(await reading(views.work()));
    if (before) return { settled: false, ...before };
    if (views.activity() !== activity) return began;
    const [stored, printed, shown] = await Promise.all([
      reading(views.stored(quick)),
      reading(views.printed()),
      views.shown(),
    ]);
    const [work, unmade] = await Promise.all([
      reading(views.work()),
      reading(views.derived(stored)),
    ]);
    const after = waitingFor({ ...work, open: [...work.open, ...unmade] });
    if (after) return { settled: false, ...after };
    if (views.activity() !== activity) return began;
    let { problems, notices } = views.evidence();
    const { matching, discrepancies } = compareWorlds(stored, printed);
    const offline = outOfReach(matching[0].world.workshop, stored.workshop);
    const untold = outdated || isStaleAfterLoss(shown);
    const hasNotLanded = ({ action }: Told) => !matching.some(({ landed }) => landed.has(action));
    const unsaved = [...doubted, ...(discrepancies.length ? [] : inVain)].filter(hasNotLanded);
    const theirs = storedFor(stored, person());
    const gone = goneFrom(seen, theirs);
    const troubled = outcomes.some((outcome) => outcome !== "done");
    const closes = !outdated && !troubled && latest !== null && DELETES.has(latest.do);
    const found = [
      ...discrepancies,
      ...compareAccess(stored),
      ...failedWork(work),
      ...compareTold([...refused, ...unsaved], notices),
      ...compareRefusals(problems),
      ...compareProblems(problems, notices, shown, { gone, troubled, taken, offline }),
      ...(closes ? compareStay(shown, gone) : []),
      ...(untold ? [] : compareShown(shown, theirs)),
    ];
    if (!found.length && reload) {
      if (ended.aborted) throw new Unread("the check has ended");
      const reloaded = await views.reloaded();
      found.push(...(untold ? [] : compareReload(shown, reloaded)));
      found.push(...compareShown(reloaded, theirs));
      const loading = views.waiting();
      if (loading !== null) return { settled: false, idle: true, detail: loading };
      ({ problems, notices } = views.evidence());
      const known = { gone, troubled, taken, offline };
      found.push(...compareProblems(problems, notices, reloaded, known));
    }
    const judged = ["api", "printer", "browser", ...shown.facts.map(({ name }) => `page ${name}`)];
    const read = { stored, printed, problems, failed: work.failed };
    return { settled: true, discrepancies: found, judged, read, matching };
  };

  const failedRead = (errors: ReadFailed[]): Extract<Look, { settled: true }> => ({
    settled: true,
    discrepancies: [...new Set(errors.map(({ message }) => message))].map((found) => ({
      kind: "api-error",
      subject: "public API",
      expected: "an answer",
      found,
    })),
    judged: [],
    read: null,
    matching: candidates,
  });

  const lookSafely = async (ended: AbortSignal, asked: Asked): Promise<Look> => {
    try {
      return await look(ended, asked);
    } catch (error) {
      if (!(error instanceof ReadFailed)) throw error;
      return failedRead([error]);
    }
  };

  const settle = async (view: Extract<Look, { settled: true }>) => {
    const { read, matching } = view;
    if (!read) return views.endCheck(null);
    const { stored, failed } = read;
    candidates = matching.map(({ world, landed }) => ({ world: adopt(world, stored), landed }));
    previous = stored;
    for (const [resource, as] of seenIn(storedFor(stored, person()))) seen.set(resource, as);
    outcomes = [];
    latest = null;
    refused = [];
    doubted = [];
    inVain = [];
    heard = views.evidence().notices.length;
    for (const { id } of failed) failures.add(id);
    await views.endCheck(read);
  };

  const giveUp = async (
    reason: Inconclusive,
    detail: string,
    took: Took,
    unended: string | null = null,
  ): Promise<Verdict> => {
    await views.endCheck(null).catch(() => undefined);
    return { verdict: "inconclusive", reason, detail, unended, ...took };
  };

  const isAtRest = async (): Promise<boolean> => {
    try {
      for (let answers = 0; answers < ANSWERS; answers += 1)
        if ((await views.work()).open.length) return false;
      return !(await views.derived(await views.stored())).length;
    } catch (error) {
      if (error instanceof Unreachable || error instanceof ReadFailed) return false;
      throw error;
    }
  };

  const unendedSince = async (activity: number): Promise<string | null> => {
    const before = views.unended(activity);
    if (before === null || !(await isAtRest())) return null;
    return isDeepStrictEqual(views.unended(activity), before) ? before.found : null;
  };

  const lookWithin = async (
    ms: number,
    asked: Asked,
  ): Promise<Look | { gone: Inconclusive; detail: string }> => {
    if (views.lost()) return { gone: "browser-lost", detail: "the page is closed or crashed" };
    const ended = new AbortController();
    const overdue = pause(Math.max(ms, 0), null, { signal: ended.signal }).then(() => {
      throw new Unread("a view did not answer in time");
    });
    try {
      return await Promise.race([lookSafely(ended.signal, asked), overdue]);
    } catch (error) {
      if (!(error instanceof Error)) throw error;
      if (views.lost()) return { gone: "browser-lost", detail: error.message };
      if (error instanceof Unreachable) return { gone: "unreachable", detail: error.message };
      if (error instanceof Unread) return { settled: false, idle: false, detail: error.message };
      throw error;
    } finally {
      ended.abort();
      overdue.catch(() => undefined);
    }
  };

  const arePrintersRight = async ({ models }: Stored): Promise<boolean> => {
    if (!views.printing) return true;
    try {
      const printing = await views.printing(models);
      return candidates.some(
        ({ world }) => !compareWorkshop(world.workshop, printing, models).length,
      );
    } catch (error) {
      if (error instanceof Unreachable || error instanceof ReadFailed) return true;
      throw error;
    }
  };

  const check = async ({
    outdated = false,
    reload = true,
    isLasting = () => false,
    withinMs = 0,
    ...special
  }: Special = {}): Promise<Verdict> => {
    const { patienceMs, timeoutMs, quick } = { ...usual, ...special };
    const limitMs = timeoutMs + withinMs;
    const begun = performance.now();
    const activity = views.activity();
    const elapsed = () => performance.now() - begun;
    let disagreed = 0;
    let workMs = 0;
    let before = 0;
    let since: number | null = null;
    for (;;) {
      const view = await lookWithin(limitMs - elapsed(), { outdated, reload, quick });
      const now = elapsed();
      if (answered.length) {
        const { discrepancies } = failedRead(answered);
        answered = [];
        await views.endCheck(null).catch(() => undefined);
        return { verdict: "disagrees", discrepancies, ms: elapsed(), workMs };
      }
      if ("gone" in view) return giveUp(view.gone, view.detail, { ms: now, workMs });
      let detail = "";
      if (view.settled) {
        const { discrepancies, judged } = view;
        disagreed += now - (since ?? now);
        since = now;
        const enough = isLasting(discrepancies) ? LASTING_MS : patienceMs;
        if (!discrepancies.length || (disagreed >= enough && now >= withinMs)) {
          await settle(view);
          const took = { ms: elapsed(), workMs };
          if (!discrepancies.length) return { verdict: "agrees", judged, ...took };
          return { verdict: "disagrees", discrepancies, ...took };
        }
        detail = discrepancies.map(describe).join("; ");
        const stored = view.read?.stored;
        while (stored && elapsed() < withinMs && !(await arePrintersRight(stored)))
          await pause(POLL_MS.work);
      } else {
        since = null;
        if (!view.idle) {
          disagreed = 0;
          workMs += now - before;
        }
        detail = view.detail;
      }
      before = now;
      if (now >= limitMs) {
        const discrepancies = compareRefusals(views.evidence().problems);
        if (!discrepancies.length) {
          const unended = !view.settled && view.idle ? await unendedSince(activity) : null;
          return giveUp("unsettled", detail, { ms: now, workMs }, unended);
        }
        await views.endCheck(null).catch(() => undefined);
        return { verdict: "disagrees", discrepancies, ms: now, workMs };
      }
      await pause(!view.settled && view.idle ? POLL_MS.page : POLL_MS.work);
    }
  };

  const note = (action: Action, outcome: Outcome, by: Doer = "user") => {
    if (action.intent.do === "delete-collection") {
      const { collection } = action.intent;
      taken = taken.filter((path) => path !== collection);
      if (by === "colleague") taken.push(collection);
    }
    candidates = advance(candidates, action, outcome);
    if (action.intent.do === "come-in") seen.clear();
    outcomes.push(outcome);
    latest = action.intent;
    const now = views.evidence().notices.length;
    for (const told of [...refused, ...doubted, ...inVain]) told.to ??= now;
    if (outcome === "refused" && by === "user") refused.push({ action, from: heard, to: null });
    if (outcome === "doubtful") doubted.push({ action, from: heard, to: null });
    if (outcome === "done" && by === "user" && mayBeInVain(action.intent))
      inVain.push({ action, from: heard, to: null });
    heard = now;
    return action;
  };

  const nothing = {
    models: [],
    trash: [],
    purged: [],
    collections: [],
    trashedCollections: [],
    orders: [],
  };
  const deadline = performance.now() + usual.timeoutMs;
  let initial: Stored;
  for (;;) {
    const late = performance.now() > deadline;
    try {
      const { open, failed } = await views.work();
      for (const { id } of failed) failures.add(id);
      initial = await views.stored(usual.quick);
      open.push(...(await views.derived(initial)));
      if (!open.length) break;
      if (late) throw new Unreachable(`The installation did not settle: ${open.join(", ")}`);
    } catch (error) {
      if (late || !(error instanceof ErrorAnswered)) throw error;
      answered.push(error);
    }
    await pause(POLL_MS.work);
  }
  previous = initial;
  for (const [resource, as] of seenIn(initial)) seen.set(resource, as);
  candidates = [{ world: adopt(nothing, initial), landed: new Set() }];

  return {
    record: (intent: Intent, outcome: Outcome, by?: Doer): Action => note({ intent }, outcome, by),
    retry: (action: Action, outcome: Outcome): Action => note(action, outcome),
    check,
    said: views.said,
    state: () => ({ world: candidates[0].world, stored: previous ?? initial }),
  };
}

export type Observer = Awaited<ReturnType<typeof createObserver>>;
