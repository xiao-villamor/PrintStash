export function parseSeed(value: string) {
  if (!/^(0|[1-9]\d{0,9})$/.test(value) || Number(value) > 0xffff_ffff) {
    throw new Error("Expected an unsigned 32-bit seed");
  }
  return Number(value);
}

export function journey(seed: number, minimal: boolean) {
  let state = seed;
  function choose<T>(choices: readonly T[]): T {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return choices[state % choices.length];
  }
  const delay = choose([0, 60, 160]);
  const prefix = choose([
    ["reload-root"],
    ["reload-root", "reload-root"],
    ["history-root", "reload-root"],
  ] as const);
  const suffix = choose([
    ["back", "forward"],
    ["reload", "back", "forward"],
  ] as const);
  const core = ["link", "cancel", "reload"] as const;
  return { delay, actions: minimal ? core : [...prefix, ...core, ...suffix] };
}

export type Plate = 1 | 2;
export type PrintAction =
  | "open"
  | `choose-b-plate-${Plate}`
  | "refresh"
  | "withdraw-b"
  | "replace-a"
  | "replace-b"
  | "cancel-button"
  | "cancel-escape"
  | "send-double-click"
  | "send-double-enter"
  | "send-same-tick";

/** A stream of unsigned 32-bit numbers that a seed decides. */
export function mulberry32(seed: number) {
  let state = seed;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let mixed = Math.imul(state ^ (state >>> 15), state | 1);
    mixed ^= mixed + Math.imul(mixed ^ (mixed >>> 7), mixed | 61);
    return (mixed ^ (mixed >>> 14)) >>> 0;
  };
}

export function printJourney(seed: number, minimal: boolean) {
  const next = mulberry32(seed);
  const choose = <T>(choices: readonly T[]): T => choices[next() % choices.length];
  const plate = () => choose<PrintAction>(["choose-b-plate-1", "choose-b-plate-2"]);
  const cancel = () => choose<PrintAction>(["cancel-button", "cancel-escape"]);
  const optional = (...actions: PrintAction[]) => {
    const chosen = choose([[], actions]);
    return minimal ? [] : chosen;
  };
  const delay = choose([0, 60, 160]);
  const rehearsal = optional("open", plate(), cancel());
  const chosen = plate();
  const extraRefresh = optional("refresh");
  const change = choose<PrintAction>(["withdraw-b", "replace-a", "replace-b"]);
  const settled = optional("refresh");
  const cancelled = cancel();
  const again = choose([[], [plate()]]);
  const lastRefresh = optional("refresh");
  const send = choose<PrintAction>(["send-double-click", "send-double-enter", "send-same-tick"]);
  const actions: PrintAction[] = [
    ...rehearsal,
    "open",
    chosen,
    "refresh",
    ...extraRefresh,
    change,
    ...settled,
    cancelled,
    "open",
    ...(change === "replace-a" ? again : []),
    ...lastRefresh,
    send,
  ];
  return { delay, actions };
}

export const CHECKS = {
  "Check cancelled dialog": "reopened",
  "Check opened revision": "stale-opening",
  "Check chosen revision": "reselected",
  "Check withdrawn revision": "substituted",
  "Check cancelled print": "ordered",
  "Check single delivery": "misdelivered",
} as const;
export type Check = keyof typeof CHECKS;
export type Defect = (typeof CHECKS)[Check];

/** Every way a run can end without judging the product, with the check to run next. */
export const INCONCLUSIVE = {
  "browser-missing":
    "Playwright Chromium is not installed. Check: pnpm exec playwright install chromium",
  "browser-closed": "Chromium stopped during the run. Check: free -h, then replay this seed",
  "isolation-unavailable":
    "The sandbox could not start with loopback as its only link. Check: unshare -Urnpf --mount-proc ip -o link",
  "server-unavailable":
    "The application or its printer emulator did not respond. Check: pnpm test:e2e:pr",
  interrupted: "The run was stopped before it finished. Check: replay this seed",
  unclassified:
    "The run ended without a recognised cause. Check: pnpm install --frozen-lockfile, then replay this seed",
} as const;
export type Inconclusive = keyof typeof INCONCLUSIVE;
export type Outcome = "passed" | Inconclusive | Defect;

/** Thrown by the journeys when a failed run finds its services gone. */
export const SERVICES_DOWN = "Services stopped responding";
/** Thrown by the journeys when a failed run finds its browser gone. */
export const BROWSER_CLOSED = "Browser closed during the journey";

/** Throws the cause a failed journey must be blamed on when the product is not at fault. */
export async function requireRunningServices(
  browser: { isConnected(): boolean },
  services: readonly (() => Promise<boolean>)[],
) {
  if (!browser.isConnected()) throw new Error(BROWSER_CLOSED);
  const answers = await Promise.all(services.map((service) => service().catch(() => false)));
  if (answers.includes(false)) throw new Error(SERVICES_DOWN);
}

type Failure = { message?: string };
type Step = { title: string; error?: unknown; steps?: Step[] };
type Suite = {
  suites?: Suite[];
  specs: { tests: { results: { status?: string; errors: Failure[]; steps?: Step[] }[] }[] }[];
};
export type ExplorationReport = {
  errors: Failure[];
  stats: { expected: number; unexpected: number };
  suites: Suite[];
};

const isCheck = (title: string): title is Check => Object.hasOwn(CHECKS, title);
export const isInconclusive = (outcome: Outcome): outcome is Inconclusive =>
  Object.hasOwn(INCONCLUSIVE, outcome);

const includes = (errors: Failure[], pattern: RegExp) =>
  errors.some(({ message }) => pattern.test(message ?? ""));

export type Exploration = { outcome: Outcome; path: string[] };

export function classify(code: number | null, report: ExplorationReport): Exploration {
  if (includes(report.errors, /config\.webServer|for the plugin setup to run/))
    return { outcome: "server-unavailable", path: [] };
  const result = report.suites[0]?.suites?.[0]?.specs[0]?.tests[0]?.results[0];
  if (report.errors.length || !result) return { outcome: "unclassified", path: [] };
  const steps = result.steps ?? [];
  const path = steps.map((step) => step.title);
  if (includes(result.errors, /^(?:Error: )?browserType\.launch: Executable doesn't exist/))
    return { outcome: "browser-missing", path };
  if (includes(result.errors, new RegExp(`^(?:Error: )?${BROWSER_CLOSED}`)))
    return { outcome: "browser-closed", path };
  if (includes(result.errors, new RegExp(`^(?:Error: )?${SERVICES_DOWN}`)))
    return { outcome: "server-unavailable", path };
  if (code === 0 && report.stats.expected === 1 && result.status === "passed")
    return { outcome: "passed", path };
  const check = steps
    .flatMap((step) => [step, ...(step.steps ?? [])])
    .filter((step) => step.error)
    .map((step) => step.title)
    .find(isCheck);
  if (
    check &&
    code === 1 &&
    report.stats.unexpected === 1 &&
    result.status === "failed" &&
    result.errors.length === 1
  )
    return { outcome: CHECKS[check], path };
  return { outcome: "unclassified", path };
}

export async function confirmDefect(
  defect: Defect,
  actions: readonly string[],
  replay: () => Promise<Exploration>,
) {
  let length: number | undefined;
  for (let attempt = 0; attempt < 3; attempt++) {
    const { outcome, path } = await replay();
    if (outcome !== defect || !path.length || path.some((step, i) => actions[i] !== step))
      return null;
    if (length !== undefined && path.length !== length) return null;
    length = path.length;
  }
  return actions.slice(0, length);
}
