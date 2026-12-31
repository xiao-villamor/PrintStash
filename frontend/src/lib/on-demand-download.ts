/**
 * Download a file the server derives on demand.
 *
 * The server prepares it in a background Job on first request and answers 202
 * until it is ready, so the download waits, polling once a second as the 3D
 * preview does. A refusal arrives as the derivative's reason and is reported as
 * its cause, never as a network problem.
 */
import { getDerivedBlob, saveBlob } from "@/lib/api/request";
import { derivativeFailureCause, derivativeFailureMessage } from "@/lib/derivative-failures";
import { parseApiError } from "@/lib/errors";

export const POLL_MS = 1000;
// A conversion is bounded by the server's worker timeout; a longer wait means
// the native lane is busy, and the user can come back for the same file.
export const MAX_POLLS = 900;

export type DownloadOutcome = { saved: true } | { saved: false; message: string };

export interface OnDemandDownload {
  fetch?: typeof getDerivedBlob;
  wait?: (ms: number) => Promise<void>;
  save?: typeof saveBlob;
}

export function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** A 422's reason as the sentence a reader can act on; rethrows anything else. */
export function refusalMessage(cause: unknown): string {
  const error = parseApiError(cause);
  if (error.status !== 422) throw cause;
  return derivativeFailureMessage(derivativeFailureCause(error.code));
}

/**
 * Wait for the file at `path` and save it as `filename`. Resolves with why
 * nothing was saved when the server refused or is still preparing it
 * (`stillPreparing`); rejects on any other API error.
 */
export async function downloadOnDemand(
  path: string,
  filename: string,
  stillPreparing: string,
  { fetch = getDerivedBlob, wait = delay, save = saveBlob }: OnDemandDownload = {},
): Promise<DownloadOutcome> {
  for (let poll = 0; poll < MAX_POLLS; poll += 1) {
    let response;
    try {
      response = await fetch(path);
    } catch (cause) {
      return { saved: false, message: refusalMessage(cause) };
    }
    if (response.ready) {
      save(response.blob, filename);
      return { saved: true };
    }
    await wait(POLL_MS);
  }
  return { saved: false, message: stillPreparing };
}
