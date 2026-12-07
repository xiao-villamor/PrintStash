/**
 * Download an STL or 3MF Artifact as a compact canonical 3MF.
 *
 * The server prepares the package in a background Job on first request and
 * answers 202 until it is ready, so the download waits, polling once a second
 * as the 3D preview does. A refusal arrives as the derivative's reason and is
 * reported as its cause, never as a network problem.
 */
import { getDerivedBlob, saveBlob } from "@/lib/api/request";
import { derivativeFailureCause, derivativeFailureMessage } from "@/lib/derivative-failures";
import { parseApiError } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import type { FileRead } from "@/types";

/** The Artifact types the canonical writer reads. */
export const CANONICAL_3MF_TYPES: ReadonlySet<FileRead["file_type"]> = new Set(["stl", "3mf"]);

const POLL_MS = 1000;
// A conversion is bounded by the server's worker timeout; a longer wait means
// the native lane is busy, and the user can come back for the same package.
const MAX_POLLS = 900;

export type Canonical3mfOutcome = { saved: true } | { saved: false; message: string };

export interface Canonical3mfDownload {
  fetch?: typeof getDerivedBlob;
  wait?: (ms: number) => Promise<void>;
  save?: typeof saveBlob;
}

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** `part.stl` → `part.3mf`, as the server names the package. */
export function canonical3mfFilename(originalFilename: string): string {
  const dot = originalFilename.lastIndexOf(".");
  return `${dot > 0 ? originalFilename.slice(0, dot) : originalFilename}.3mf`;
}

/**
 * Wait for the package and save it. Resolves with why nothing was saved when
 * the server refused or is still preparing; rejects on any other API error.
 */
export async function downloadCanonical3mf(
  fileId: number,
  originalFilename: string,
  { fetch = getDerivedBlob, wait = delay, save = saveBlob }: Canonical3mfDownload = {},
): Promise<Canonical3mfOutcome> {
  const path = `/api/v1/files/${fileId}/canonical-3mf`;
  for (let poll = 0; poll < MAX_POLLS; poll += 1) {
    let response;
    try {
      response = await fetch(path);
    } catch (cause) {
      const error = parseApiError(cause);
      // 422 carries the reason the package could not be made.
      if (error.status !== 422) throw cause;
      return {
        saved: false,
        message: derivativeFailureMessage(derivativeFailureCause(error.code)),
      };
    }
    if (response.ready) {
      save(response.blob, canonical3mfFilename(originalFilename));
      return { saved: true };
    }
    await wait(POLL_MS);
  }
  return {
    saved: false,
    message: uiText("The compact 3MF is still being prepared. Try again in a few minutes."),
  };
}
