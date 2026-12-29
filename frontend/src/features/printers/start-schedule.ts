import { useState } from "react";
import { skipToken, useQuery } from "@tanstack/react-query";
import { getCheapestStart } from "@/lib/api/fleet";
import { formatMoney } from "@/lib/currency";
import { formatNumber, parseApiInstant } from "@/lib/format";
import { currentLocale, uiText, type MessageKey } from "@/lib/locale";
import type {
  CheapestStart,
  PrintJobRead,
  QueueJobCreate,
  RoutingStrategy,
  StartRequest,
} from "@/types";

const HOUR = 3_600_000;
const DAY = 24 * HOUR;

/** The furthest start the API accepts for each choice. */
export const START_LIMIT = { at_time: 366 * DAY, cheapest: 14 * DAY } as const;

/** Both times stay in the draft, so switching between choices loses neither. */
export interface StartDraft {
  mode: StartRequest["mode"];
  at: string;
  latest: string;
}

/** What will print and where it may go: all a cheapest start depends on. */
export interface StartTarget {
  fileId: number;
  plateIndex: number | null;
  strategy: RoutingStrategy;
  printerId: number | null;
  targetGroup: string | null;
}

const refusalText = {
  cheapest_start_needs_printer: "fleet.start.needsPrinter",
  cheapest_start_no_tariff: "fleet.start.noTariff",
  cheapest_start_fixed_tariff: "fleet.start.fixedTariff",
  cheapest_start_no_estimate: "fleet.start.noEstimate",
} satisfies Record<Extract<CheapestStart, { status: "unavailable" }>["reason"], MessageKey>;

/** The value of a `datetime-local` input, in the browser's time zone. */
export function localMinute(value: Date): string {
  return new Date(value.getTime() - value.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

function wholeHour(value: Date): string {
  return localMinute(new Date(Math.ceil(value.getTime() / HOUR) * HOUR));
}

export function newStartDraft(now = new Date()): StartDraft {
  return {
    mode: "asap",
    at: wholeHour(new Date(now.getTime() + HOUR)),
    latest: wholeHour(new Date(now.getTime() + DAY)),
  };
}

export function jobStartDraft(job: PrintJobRead, now = new Date()): StartDraft {
  const draft: StartDraft = { ...newStartDraft(now), mode: job.start_mode ?? "asap" };
  const at = parseApiInstant(job.scheduled_start_at);
  const latest = parseApiInstant(job.latest_start_at);
  if (draft.mode === "at_time" && at) draft.at = localMinute(at);
  if (draft.mode === "cheapest" && latest) draft.latest = localMinute(latest);
  return draft;
}

/** Whether saving the draft would move the job. Its other time is only a suggestion. */
export function changesStart(draft: StartDraft, job: PrintJobRead): boolean {
  const current = jobStartDraft(job);
  return (
    draft.mode !== current.mode ||
    (draft.mode === "at_time" && draft.at !== current.at) ||
    (draft.mode === "cheapest" && draft.latest !== current.latest)
  );
}

type ResolvedStart =
  | { request: StartRequest; problem: null }
  | { request: null; problem: MessageKey };

/** Read a draft as the instants the API stores, or say what is wrong with it. */
export function resolveStart(draft: StartDraft, now: Date): ResolvedStart {
  if (draft.mode === "asap") return { request: { mode: "asap" }, problem: null };
  const instant = new Date(draft.mode === "at_time" ? draft.at : draft.latest);
  const ahead = instant.getTime() - now.getTime();
  if (Number.isNaN(ahead)) return { request: null, problem: "fleet.start.choose" };
  if (ahead <= 0) return { request: null, problem: "fleet.start.past" };
  if (ahead > START_LIMIT[draft.mode]) return { request: null, problem: "fleet.start.tooLate" };
  const at = instant.toISOString();
  return {
    request:
      draft.mode === "at_time"
        ? { mode: "at_time", at }
        : { mode: "cheapest", latest_start_at: at },
    problem: null,
  };
}

/** “Tue 02:00” within the coming days, “Dec 29 02:00” further away. */
export function startTime(instant: Date, now = new Date()): string {
  const near = instant.getTime() - now.getTime() < 6 * DAY;
  const day = near
    ? ({ weekday: "short" } as const)
    : ({ day: "numeric", month: "short" } as const);
  const clock = { hour: "2-digit", minute: "2-digit", hourCycle: "h23" } as const;
  const format = (options: Intl.DateTimeFormatOptions) =>
    new Intl.DateTimeFormat(currentLocale(), options).format(instant);
  return `${format(day)} ${format(clock)}`;
}

/** “Starts Tue 02:00” while a job still waits for its time, null once it may start. */
export function upcomingStart(instant: string | null | undefined, now = new Date()): string | null {
  const start = parseApiInstant(instant);
  return start && start > now
    ? uiText("fleet.start.starts", { when: startTime(start, now) })
    : null;
}

/** “Start now” helps a job whose time is ahead, or whose latest start passed. */
export function waitsForStart(job: PrintJobRead, now = new Date()): boolean {
  const start = parseApiInstant(job.scheduled_start_at);
  return (
    job.state === "queued" &&
    (job.hold_reason === "start_window_missed" || (start !== null && start > now))
  );
}

/** The chosen time of a cheapest start, and what it saves when that is known. */
export function cheapestStartText(
  start: Extract<CheapestStart, { status: "available" }>,
  now = new Date(),
): string {
  const at = parseApiInstant(start.start_at);
  if (!at) throw new Error(`Invalid start: ${start.start_at}`);
  const when = startTime(at, now);
  const { saving_percent: percent, saving_amount: amount } = start;
  if (percent === 0) return uiText("fleet.start.nowCheapest");
  if (percent === null || percent < 0) return uiText("fleet.start.starts", { when });
  if (amount !== null)
    return uiText("fleet.start.amount", { when, amount: formatMoney(amount, start.currency) });
  return uiText("fleet.start.percent", {
    when,
    percent: formatNumber(percent / 100, { style: "percent", maximumSignificantDigits: 2 }),
  });
}

/**
 * A start choice, the request it makes and the cheapest start it could have.
 * An `unchanged` edit keeps its start, even once that time has passed.
 */
export function useStartSchedule({
  draft,
  target,
  unchanged = false,
}: {
  draft: StartDraft;
  target: StartTarget | null;
  unchanged?: boolean;
}) {
  const now = new Date();
  const window = resolveStart({ ...draft, mode: "cheapest" }, now).request;
  const choice =
    target &&
    window?.mode === "cheapest" &&
    (target.strategy !== "manual" || target.printerId !== null)
      ? { ...target, latestStartAt: window.latest_start_at }
      : null;
  const preview = useQuery({
    queryKey: ["cheapest-start", choice],
    queryFn: choice ? ({ signal }) => getCheapestStart(choice, signal) : skipToken,
    retry: false,
    staleTime: 60_000,
  });
  const answer: CheapestStart | undefined = preview.data;
  const refusal = answer?.status === "unavailable" ? refusalText[answer.reason] : null;
  const resolved = resolveStart(draft, now);
  const problem = unchanged
    ? null
    : (resolved.problem ?? (draft.mode === "cheapest" ? refusal : null));
  return {
    request: problem === null ? resolved.request : null,
    problem,
    cheapest: {
      checking: choice !== null && preview.isPending,
      failed: preview.isError,
      refusal,
      start: answer?.status === "available" ? answer : null,
    },
  };
}

export type StartSchedule = ReturnType<typeof useStartSchedule>;

/** The start a composer is about to queue, null for as soon as possible. */
export function plannedStart({ request, cheapest }: StartSchedule): string | null {
  const instant =
    request?.mode === "at_time"
      ? request.at
      : request?.mode === "cheapest"
        ? cheapest.start?.start_at
        : null;
  const at = parseApiInstant(instant);
  return at && startTime(at);
}

export type QueueRoute = Pick<
  QueueJobCreate,
  "file_id" | "plate_index" | "printer_id" | "target_group"
> & { strategy: RoutingStrategy };

/** The start choice of a print that is not queued yet. */
export function useQueueStart(route: QueueRoute | null, onChange?: () => void) {
  const [draft, setDraft] = useState(newStartDraft);
  const schedule = useStartSchedule({
    draft,
    target: route && {
      fileId: route.file_id,
      plateIndex: route.plate_index ?? null,
      strategy: route.strategy,
      printerId: route.printer_id ?? null,
      targetGroup: route.target_group ?? null,
    },
  });
  const { request, problem } = schedule;
  return {
    problem,
    planned: plannedStart(schedule),
    field: {
      draft,
      schedule,
      onChange: (next: StartDraft) => {
        setDraft(next);
        onChange?.();
      },
    },
    reset: () => setDraft(newStartDraft()),
    queue: (placement: Omit<QueueJobCreate, "start"> | null): QueueJobCreate | null =>
      placement && request
        ? { ...placement, ...(request.mode !== "asap" && { start: request }) }
        : null,
  };
}
