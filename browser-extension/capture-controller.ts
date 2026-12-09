/**
 * Run one capture from the user's confirmed selection to a Pending Import.
 *
 * Order is the invariant: the provider adapter resolves every selected file
 * *before* PrintStash creates the Pending Import, so a provider that refuses
 * (signed out, changed response, verification) leaves nothing behind. Once the
 * transfer starts, a file whose download fails is resolved once more, because
 * marketplace links are signed and can expire during a long transfer. The
 * transport releases a Pending Import that never received bytes.
 */
import { stableCaptureFileId, type BrowserCaptureMessage } from "./capture-adapter.ts";
import { CaptureFailure, isAbort } from "./capture-failure.ts";
import type { BrowserCaptureFile } from "./capture-transport.ts";
import type { CaptureCandidate, ProviderAdapter, ProviderPage } from "./provider-adapter.ts";
import { captureSequentialFiles } from "./sequential-capture.ts";
import { progressLabel } from "./transfer-progress.ts";

type SequentialOptions = Parameters<typeof captureSequentialFiles>[0];

/** Transport settings shared by marketplace and manual captures. */
export type CaptureTransport = Omit<SequentialOptions, "source" | "candidates" | "download">;

/** A download failure a fresh provider link may fix. */
function linkMayHaveExpired(error: unknown): boolean {
  return (
    error instanceof CaptureFailure &&
    error.diagnosticCode === "capture_download_failed" &&
    error.recovery !== "sign_in"
  );
}

export async function transferSelection(options: {
  adapter: ProviderAdapter;
  page: ProviderPage;
  draft: BrowserCaptureMessage;
  selected: readonly CaptureCandidate[];
  transport: CaptureTransport;
}): Promise<{ id: number }> {
  const { adapter, page, draft, selected, transport } = options;
  transport.progress(
    `Preparing ${selected.length === 1 ? "the selected file" : "the selected files"}…`,
  );
  const resolved = await adapter.resolve(page, draft, selected);
  return captureSequentialFiles({
    ...transport,
    source: draft.source,
    candidates: [...selected],
    async download(candidate, transfer) {
      const report = {
        signal: transfer.signal,
        progress: (loaded: number, total: number | null) => {
          transfer.progress(loaded, total);
          transport.progress(`Downloading ${candidate.filename}: ${progressLabel(loaded, total)}`);
        },
      };
      try {
        return await adapter.download(page, candidate, resolved.get(candidate.id), report);
      } catch (error) {
        if (isAbort(error) || !linkMayHaveExpired(error)) throw error;
        const again = await adapter.resolve(page, draft, [candidate]);
        return adapter.download(page, candidate, again.get(candidate.id), report);
      }
    },
  });
}

/**
 * Attach a file the user downloaded themselves to the publication's draft.
 *
 * It goes through the same session transport as a marketplace transfer, so it
 * keeps the publication's provenance and replaces an abandoned capture of it.
 */
export function transferManualFile(options: {
  draft: BrowserCaptureMessage;
  file: File;
  transport: CaptureTransport;
}): Promise<{ id: number }> {
  const { draft, file, transport } = options;
  const candidate: CaptureCandidate = {
    id: stableCaptureFileId(draft.source.source_item_id, file.name),
    filename: file.name,
    fileType: "other",
    // The Pending Import lists the file with its size before the bytes arrive.
    sizeBytes: file.size,
  };
  const upload: BrowserCaptureFile = {
    id: candidate.id,
    file,
    filename: file.name,
    mediaType: file.type || "application/octet-stream",
  };
  return captureSequentialFiles({
    ...transport,
    source: draft.source,
    candidates: [candidate],
    async download(_candidate, transfer) {
      transfer.progress(file.size, file.size);
      return upload;
    },
  });
}
