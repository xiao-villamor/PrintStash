import { ApiError, isConnectionFailure, parseApiError } from "@/lib/errors";

const BUSY_WAIT_LIMIT_MS = 10 * 60_000;
const BUSY_WAIT_STEPS_MS = [500, 1_000, 2_000, 4_000];
const CONNECTION_WAIT_STEPS_MS = [1_000, 2_000, 4_000, 8_000, 15_000, 30_000];
const LOST_PART_LIMIT = 6;

const CONNECTION_WAIT_LIMIT_MS = 24 * 60 * 60_000;

export type UploadPause = (milliseconds: number, signal: AbortSignal) => Promise<void>;

export interface UploadRetryOptions {
  signal: AbortSignal;
  onWaiting: () => void;
  pause?: UploadPause;
  /** How long after creation the server still accepts this upload. */
  expiresAfterMs?: number;
}

export interface UploadRetry {
  /** Repeat an idempotent request until the server answers it. */
  run<T>(request: (signal: AbortSignal) => Promise<T>): Promise<T>;
  partLost(cause: unknown): Promise<void>;
  partAccepted(): void;
  /** Wait for another request that is still working on the same upload. */
  contended(cause: unknown): Promise<void>;
}

const stepAt = (steps: readonly number[], index: number): number =>
  steps[Math.min(index, steps.length - 1)];

const pauseFor: UploadPause = (milliseconds, signal) =>
  new Promise((resolve, reject) => {
    const timer = setTimeout(resolve, milliseconds);
    signal.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        reject(signal.reason);
      },
      { once: true },
    );
  });

function isBusyRefusal(cause: unknown): boolean {
  const error = parseApiError(cause);
  return (
    (error.status === 429 && error.code === "rate_limited") ||
    error.code === "staging_capacity_exceeded"
  );
}

async function untilAborted(
  signal: AbortSignal,
  work: (signal: AbortSignal) => Promise<void>,
): Promise<void> {
  signal.throwIfAborted();
  const scope = new AbortController();
  const aborted = new Promise<never>((_resolve, reject) => {
    signal.addEventListener("abort", () => reject(signal.reason), {
      once: true,
      signal: scope.signal,
    });
  });
  try {
    await Promise.race([work(scope.signal), aborted]);
    signal.throwIfAborted();
  } finally {
    scope.abort();
  }
}

export function createUploadRetry({
  signal,
  onWaiting,
  pause = pauseFor,
  expiresAfterMs,
}: UploadRetryOptions): UploadRetry {
  const startedAt = Date.now();
  let unanswered = 0;
  let lostParts = 0;
  let contentions = 0;
  let contendedFor = 0;

  const waitForConnection = async (cause: unknown): Promise<void> => {
    const waited = Date.now() - startedAt;
    if (expiresAfterMs !== undefined && waited >= expiresAfterMs)
      throw new ApiError(410, "artifact_upload_expired", "artifact_upload_expired");
    if (waited >= CONNECTION_WAIT_LIMIT_MS) throw cause;
    onWaiting();
    const step = stepAt(CONNECTION_WAIT_STEPS_MS, unanswered + lostParts - 1);
    await untilAborted(signal, (scope) =>
      Promise.race([
        pause(step, scope),
        new Promise<void>((resolve) => {
          const reconnected = () => {
            unanswered = 0;
            resolve();
          };
          globalThis.addEventListener("online", reconnected, { once: true, signal: scope });
        }),
      ]),
    );
  };

  const waitForRoom = async (cause: unknown, refusals: number, waited: number) => {
    if (waited >= BUSY_WAIT_LIMIT_MS) throw cause;
    const step = stepAt(BUSY_WAIT_STEPS_MS, refusals);
    await untilAborted(signal, (scope) => pause(step, scope));
    return step;
  };

  return {
    async run(request) {
      let refusals = 0;
      let refusedFor = 0;
      for (;;) {
        try {
          const answer = await request(signal);
          unanswered = 0;
          return answer;
        } catch (cause) {
          if (isConnectionFailure(cause)) {
            unanswered += 1;
            await waitForConnection(cause);
          } else if (isBusyRefusal(cause)) {
            unanswered = 0;
            refusedFor += await waitForRoom(cause, refusals, refusedFor);
            refusals += 1;
          } else throw cause;
        }
      }
    },
    async partLost(cause) {
      if (!isConnectionFailure(cause) || lostParts >= LOST_PART_LIMIT) throw cause;
      lostParts += 1;
      await waitForConnection(cause);
    },
    partAccepted() {
      lostParts = 0;
      contentions = 0;
      contendedFor = 0;
    },
    async contended(cause) {
      contendedFor += await waitForRoom(cause, contentions, contendedFor);
      contentions += 1;
    },
  };
}
