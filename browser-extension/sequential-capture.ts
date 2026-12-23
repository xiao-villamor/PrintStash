import { vaultFetch } from "./vault-fetch.ts";
import { uploadSlotBytes } from "./slot-upload.ts";
import {
  captureTransferFetch,
  stallGuard,
  type ByteProgress,
  type TransferUpdate,
} from "./transfer-progress.ts";
import { CaptureFailure, isAbort } from "./capture-failure.ts";
import type { ProviderTransfer } from "./provider-adapter.ts";
import type { ImportGrouping, ImportIntent } from "./import-status.ts";
import { validateCaptureProfile } from "./print-profile.ts";
import type { CaptureSourceDraft, BrowserCaptureMessage } from "./capture-adapter.ts";
import { CaptureAuthenticationError, CaptureResponseError } from "./core.ts";
import {
  CAPTURE_CLEANUP_TIMEOUT_MS,
  CAPTURE_MAX_FILE_SIZE_BYTES,
  CAPTURE_MAX_IMAGES,
  CAPTURE_MAX_TOTAL_SIZE_BYTES,
  CaptureCapacityError,
  captureRichFiles,
  prepareCaptureFile,
  type BrowserCaptureFile,
} from "./capture-transport.ts";

export type CaptureCandidate = BrowserCaptureMessage["candidates"][number];

/** A request that carries no file bytes: session, declarations, finalize. */
export const CONTROL_REQUEST_TIMEOUT_MS = 60_000;
/** A single upload part, at most 8 MiB. */
export const PART_REQUEST_TIMEOUT_MS = 120_000;
/** A download or whole-file upload fails only after this long without progress. */
export const TRANSFER_STALL_MS = 60_000;

function stalledFailure(direction: "download" | "upload", cause: unknown): CaptureFailure {
  return new CaptureFailure(
    direction === "download" ? "capture_download_stalled" : "capture_vault_slot_upload_stalled",
    direction === "download"
      ? "The download stopped receiving data. Import again to continue; files already sent are kept."
      : "The upload to PrintStash stopped making progress. Import again to continue; files already sent are kept.",
    "retry",
    { providerCode: "timeout", cause },
  );
}
export class CaptureRecoveryError extends CaptureResponseError {
  constructor(message: string, code?: string) {
    super(message, code);
  }

  static override async from(response: Response, message: string) {
    const error = await super.from(response, message);
    return new CaptureRecoveryError(error.message, error.diagnosticCode);
  }
}
interface CaptureSession {
  item: { id: number; state: string };
  slots: Array<{
    source_file_id: string | null;
    state: "pending" | "uploaded";
    size_bytes: number;
    cover?: { id: string; filename: string; media_type: string; sha256: string };
    imagePosition?: number;
  }>;
  recoverable: boolean;
}
function sessionReceipt(value: unknown): CaptureSession {
  if (
    typeof value !== "object" ||
    value === null ||
    !("item" in value) ||
    typeof value.item !== "object" ||
    value.item === null ||
    !("id" in value.item) ||
    typeof value.item.id !== "number" ||
    !Number.isSafeInteger(value.item.id) ||
    value.item.id <= 0 ||
    !("state" in value.item) ||
    typeof value.item.state !== "string" ||
    !("recoverable" in value) ||
    typeof value.recoverable !== "boolean" ||
    !("slots" in value) ||
    !Array.isArray(value.slots)
  )
    throw new CaptureRecoveryError(
      "PrintStash returned an invalid capture recovery receipt. No files were transferred.",
    );
  const slots: CaptureSession["slots"] = [];
  for (const slot of value.slots) {
    if (
      typeof slot !== "object" ||
      slot === null ||
      (typeof slot.source_file_id !== "string" && slot.source_file_id !== null) ||
      (slot.state !== "uploaded" && slot.state !== "pending") ||
      !Number.isSafeInteger(slot.size_bytes) ||
      slot.size_bytes <= 0
    )
      throw new CaptureRecoveryError("PrintStash returned an invalid capture slot receipt.");
    let cover: CaptureSession["slots"][number]["cover"];
    if (slot.source_file_id === null) {
      if (
        slot.role !== "cover" ||
        typeof slot.id !== "string" ||
        !slot.id ||
        typeof slot.filename !== "string" ||
        typeof slot.media_type !== "string" ||
        typeof slot.sha256 !== "string" ||
        !/^[a-f0-9]{64}$/.test(slot.sha256)
      )
        throw new CaptureRecoveryError("PrintStash returned an invalid cover receipt.");
      cover = {
        id: slot.id,
        filename: slot.filename,
        media_type: slot.media_type,
        sha256: slot.sha256,
      };
    }
    if (
      slot.image_position !== undefined &&
      slot.image_position !== null &&
      (!cover ||
        !Number.isSafeInteger(slot.image_position) ||
        slot.image_position < 0 ||
        slot.image_position >= 64 ||
        slots.some((existing) => existing.imagePosition === slot.image_position))
    )
      throw new CaptureRecoveryError("PrintStash returned an invalid gallery position.");
    slots.push({
      ...(cover ? { cover } : {}),
      ...(Number.isSafeInteger(slot.image_position) && slot.image_position >= 0
        ? { imagePosition: slot.image_position }
        : {}),
      source_file_id: slot.source_file_id,
      state: slot.state,
      size_bytes: slot.size_bytes,
    });
  }
  return {
    item: { id: value.item.id, state: value.item.state },
    slots,
    recoverable: value.recoverable,
  };
}
async function digest(bytes: ArrayBuffer): Promise<string> {
  return [...new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))]
    .map((byte) => byte.toString(16).padStart(2, "0"))
    .join("");
}

/** Only opaque request identity is persisted. URLs resolved by download never leave memory. */
export async function captureSequentialFiles(options: {
  vault: string;
  authorization: string;
  source: CaptureSourceDraft;
  title?: string;
  collectionId?: number;
  onReady?: ImportIntent;
  grouping?: ImportGrouping;
  legacyServer?: boolean;
  importAgain?: boolean;
  tags?: string[];
  cover?: BrowserCaptureFile;
  gallery?: Array<{
    id: string;
    filename: string;
    download(signal?: AbortSignal): Promise<BrowserCaptureFile>;
  }>;
  candidates: CaptureCandidate[];
  /** Fetch one file's bytes. Report progress: a download without any is stopped. */
  download(candidate: CaptureCandidate, transfer: ProviderTransfer): Promise<BrowserCaptureFile>;
  storage: {
    get(keys: string | string[]): Promise<Record<string, unknown>>;
    set(values: Record<string, unknown>): Promise<void>;
    remove(keys: string | string[]): Promise<void>;
  };
  progress(message: string): void;
  /** How far the whole selection has moved, with the bytes of the file in flight. */
  transferProgress?: (update: TransferUpdate) => void;
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
  /** Waits before resending bytes; tests shorten them. */
  retryDelaysMs?: readonly number[];
}): Promise<{ id: number }> {
  const { vault, authorization, source, candidates, storage, signal, progress } = options;
  // Each file and gallery image is one unit: half for its download, half for
  // its upload. A unit already confirmed by an earlier attempt counts as done.
  let units = candidates.length;
  let unit = 0;
  let last: TransferUpdate | null = null;
  function moved(phase: TransferUpdate["phase"], loaded: number, total: number | null) {
    const within = total !== null && total > 0 ? Math.min(1, loaded / total) : 0;
    const share = phase === "download" ? within / 2 : (1 + within) / 2;
    last = { fraction: Math.min(1, (unit + share) / Math.max(1, units)), phase, loaded, total };
    options.transferProgress?.(last);
  }
  /** Fill the bar while keeping the bytes of the last transfer it reported. */
  function transferred() {
    unit = units;
    options.transferProgress?.(
      last ? { ...last, fraction: 1 } : { fraction: 1, phase: "upload", loaded: 0, total: null },
    );
  }
  const uploadMoved: ByteProgress = (loaded, total) => moved("upload", loaded, total);
  const fetchImpl = options.fetchImpl ?? vaultFetch;
  const base = vault.replace(/\/$/, "");
  const headers = { Authorization: `Bearer ${authorization}`, "Content-Type": "application/json" };
  async function request(
    path: string,
    init?: RequestInit,
    limit: AbortSignal = AbortSignal.timeout(CONTROL_REQUEST_TIMEOUT_MS),
    send: typeof fetch = fetchImpl,
  ): Promise<Response> {
    const result = await send(`${base}/api/v1/inbox${path}`, {
      ...init,
      headers: { ...headers, ...init?.headers },
      signal: signal ? AbortSignal.any([signal, limit]) : limit,
    });
    if (result.status === 401) throw new CaptureAuthenticationError();
    if (result.status === 507) throw new CaptureCapacityError("staging_capacity_exceeded");
    return result;
  }
  /**
   * Send slot bytes. A part has a per-request limit; a whole file has none, only
   * a stall limit that its upload progress resets.
   */
  async function sendBytes(path: string, init: RequestInit): Promise<Response> {
    if (!(init.body instanceof Blob))
      return request(path, init, AbortSignal.timeout(PART_REQUEST_TIMEOUT_MS));
    // Without upload progress nothing could reset a stall limit, and a slow
    // upload would be cut off. An injected fetch, or a context without XHR,
    // sends the file until it ends or the import is cancelled.
    if (options.fetchImpl || typeof XMLHttpRequest === "undefined")
      return request(path, init, new AbortController().signal);
    const guard = stallGuard(undefined, TRANSFER_STALL_MS);
    const transferFetch = captureTransferFetch((loaded, total) => {
      guard.kick();
      uploadMoved(loaded, total);
    }, vaultFetch);
    try {
      return await request(path, init, guard.signal, transferFetch);
    } catch (error) {
      if (guard.stalled && isAbort(error)) throw stalledFailure("upload", error);
      throw error;
    } finally {
      guard.dispose();
    }
  }
  /** Download one file, stopping it only when it makes no progress. */
  async function downloadFile(candidate: CaptureCandidate): Promise<BrowserCaptureFile> {
    const guard = stallGuard(signal, TRANSFER_STALL_MS);
    try {
      return await options.download(candidate, {
        signal: guard.signal,
        progress: (loaded, total) => {
          guard.kick();
          moved("download", loaded, total);
        },
      });
    } catch (error) {
      if (guard.stalled && isAbort(error)) throw stalledFailure("download", error);
      throw error;
    } finally {
      guard.dispose();
    }
  }
  // Older releases route this probe to /inbox/{item_id}, which can fail
  // path validation or reject a paired-device credential.
  const capability = options.legacyServer ? null : await request("/capture-capabilities");
  const support: unknown = capability?.ok ? await capability.json() : null;
  const resumable =
    typeof support === "object" &&
    support !== null &&
    "resumable_slots" in support &&
    support.resumable_slots === true;
  const parts =
    typeof support === "object" &&
    support !== null &&
    "upload_parts" in support &&
    support.upload_parts === true;
  const sendSlot = (slotId: string, file: Blob, mediaType: string) =>
    uploadSlotBytes({
      send: sendBytes,
      server: base,
      slotId,
      file,
      mediaType,
      parts,
      progress: uploadMoved,
      signal,
      ...(options.retryDelaysMs ? { retryDelaysMs: options.retryDelaysMs } : {}),
    });
  if (capability === null || capability.status === 404 || (capability.ok && !resumable)) {
    if (options.gallery?.length)
      throw new CaptureRecoveryError("Update PrintStash to preserve the provider gallery.");
    // Older servers retain their established transport and validation contract.
    const files: BrowserCaptureFile[] = [];
    for (const [index, candidate] of candidates.entries()) {
      unit = index;
      files.push(await downloadFile(candidate));
    }
    const result = await captureRichFiles({
      ...options,
      onReady: undefined,
      sourceUrl: source.canonical_url,
      captureSource: source,
      files,
    });
    if (
      typeof result !== "object" ||
      result === null ||
      !("id" in result) ||
      typeof result.id !== "number"
    )
      throw new Error("Invalid capture receipt.");
    return { id: result.id };
  }
  if (!capability.ok)
    throw await CaptureRecoveryError.from(
      capability,
      `PrintStash readiness check failed (${capability.status}).`,
    );
  const supportsPreferences =
    typeof support === "object" &&
    support !== null &&
    "capture_preferences" in support &&
    support.capture_preferences === true;
  if ((options.collectionId !== undefined || options.tags?.length) && !supportsPreferences)
    throw new CaptureRecoveryError(
      "Update PrintStash to send collection and tag suggestions, or choose them in Pending Imports.",
    );
  if (
    options.cover &&
    !(
      typeof support === "object" &&
      support !== null &&
      "resumable_cover" in support &&
      support.resumable_cover === true
    )
  )
    throw new CaptureRecoveryError(
      "Update PrintStash to include a recoverable cover, or add it after importing.",
    );
  if (
    options.cover &&
    (options.cover.file.size > 15 * 1024 * 1024 ||
      options.cover.file.size === 0 ||
      !["image/jpeg", "image/png", "image/webp"].includes(options.cover.mediaType))
  )
    throw new CaptureRecoveryError("Choose a JPEG, PNG or WebP cover up to 15 MiB.");
  const preparedCover = options.cover
    ? await prepareCaptureFile(options.cover, "cover", "cover")
    : undefined;
  const images = options.gallery?.length
    ? [
        ...(preparedCover && options.cover
          ? [
              {
                id: preparedCover.declaration.sha256,
                filename: preparedCover.declaration.filename,
                download: async () => options.cover!,
              },
            ]
          : []),
        ...options.gallery,
      ]
    : undefined;
  if (
    images &&
    (!(
      typeof support === "object" &&
      support !== null &&
      "resumable_gallery" in support &&
      support.resumable_gallery === true
    ) ||
      images.length > CAPTURE_MAX_IMAGES)
  )
    throw new CaptureRecoveryError(
      `Gallery transfer needs a compatible PrintStash server and at most ${CAPTURE_MAX_IMAGES} selected images.`,
    );
  const supportsProfiles =
    typeof support === "object" &&
    support !== null &&
    "schema_versions" in support &&
    Array.isArray(support.schema_versions) &&
    support.schema_versions.includes(3);
  const profiles = Object.fromEntries(
    candidates.filter((c) => c.profile).map((c) => [c.id, validateCaptureProfile(c.profile, c.id)]),
  );
  const account =
    typeof support === "object" && support !== null && "owner_user_id" in support
      ? support.owner_user_id
      : undefined;
  if (typeof account !== "number" || !Number.isSafeInteger(account) || account <= 0)
    throw new CaptureRecoveryError("PrintStash returned invalid capture capabilities.");
  // The account, not the credential, owns a recoverable capture: an API-key
  // connection signs in again each time the popup opens.
  const key = `capture-request:${await digest(new TextEncoder().encode(JSON.stringify([base, account, source.canonical_url, candidates.map((c) => c.id).sort(), ...(images ? [images.map((image) => [image.id, image.filename])] : [])])).buffer)}`;
  const saved = (await storage.get(key))[key];
  const requestKey =
    typeof saved === "string" && /^[a-zA-Z0-9_-]{1,64}$/.test(saved) ? saved : crypto.randomUUID();
  await storage.set({ [key]: requestKey });
  const created = await request("/capture-sessions", {
    method: "POST",
    body: JSON.stringify({
      request_key: requestKey,
      ...(options.onReady &&
      typeof support === "object" &&
      support !== null &&
      "import_intent" in support &&
      support.import_intent === true
        ? { on_ready: options.onReady, import_again: options.importAgain === true }
        : {}),
      ...(options.grouping &&
      typeof support === "object" &&
      support !== null &&
      "grouping" in support &&
      support.grouping === true
        ? { grouping: options.grouping }
        : {}),
      ...(images
        ? { gallery: images.map((image) => ({ id: image.id, name: image.filename })) }
        : preparedCover
          ? { cover: preparedCover.declaration }
          : {}),
      ...(supportsProfiles && Object.keys(profiles).length ? { schema_version: 3, profiles } : {}),
      source_url: source.canonical_url,
      capture_source: source,
      title: options.title ?? null,
      ...(supportsPreferences
        ? { collection_id: options.collectionId ?? null, tags: options.tags ?? [] }
        : {}),
      files: candidates.map((c) => ({
        id: c.id,
        name: c.filename,
        file_type: c.fileType,
        size: c.sizeBytes ?? null,
      })),
    }),
  });
  if (!created.ok)
    throw await CaptureRecoveryError.from(
      created,
      `PrintStash could not recover this capture (${created.status}). Reopen Pending Imports to inspect the previous capture.`,
    );
  const session = sessionReceipt(await created.json());
  if (["review", "importing", "completed"].includes(session.item.state)) {
    await storage.remove(key);
    return session.item;
  }
  if (!session.recoverable) {
    await storage.remove(key);
    throw new CaptureRecoveryError(
      "Staging expired. Capture again to download fresh files from this source.",
    );
  }
  if (
    session.slots.some(
      (slot) =>
        slot.imagePosition !== undefined &&
        (!images ||
          slot.imagePosition >= images.length ||
          slot.cover?.filename !== images[slot.imagePosition]?.filename),
    )
  )
    throw new CaptureRecoveryError(
      "PrintStash returned a gallery that does not match this selection.",
    );
  const coverSlots = session.slots.filter((slot) => slot.cover && slot.imagePosition === undefined);
  if (coverSlots.length > 1)
    throw new CaptureRecoveryError("PrintStash returned multiple cover receipts.");
  const coverSlot = coverSlots[0];
  if (
    preparedCover &&
    !images &&
    (!coverSlot ||
      coverSlot.size_bytes !== preparedCover.declaration.size_bytes ||
      coverSlot.cover?.filename !== preparedCover.declaration.filename ||
      coverSlot.cover?.sha256 !== preparedCover.declaration.sha256 ||
      coverSlot.cover?.media_type !== preparedCover.declaration.media_type)
  )
    throw new CaptureRecoveryError(
      "The selected cover does not match this capture. Reselect the original cover.",
    );
  if (coverSlot?.state === "pending" && !preparedCover)
    throw new CaptureRecoveryError(
      "Reselect the original cover to continue this capture. Confirmed model files are preserved.",
    );
  // A capture that confirmed no bytes is released when its transfer fails,
  // so it never holds the publication. One with confirmed bytes stays for
  // recovery. A receipt that does not match this request stays as well: the
  // user recovers it by reselecting the original files.
  let bytesConfirmed = session.slots.some((slot) => slot.state === "uploaded");
  // The server may hold bytes whose reply never arrived. Only an answer that
  // refuses them proves it does not, so anything else leaves the capture alone.
  let unanswered = false;
  const sendCaptureBytes = async (...request: Parameters<typeof sendSlot>) => {
    unanswered = true;
    const reply = await sendSlot(...request);
    if (reply.ok || reply.status < 500) unanswered = false;
    return reply;
  };
  try {
    let total = session.slots
      .filter((s) => s.state === "uploaded")
      .reduce((sum, s) => sum + s.size_bytes, 0);
    units = candidates.length + (images?.length ?? 0);
    for (const [index, candidate] of candidates.entries()) {
      unit = index;
      if (session.slots.some((s) => s.source_file_id === candidate.id && s.state === "uploaded"))
        continue;
      progress(`Downloading ${index + 1}/${candidates.length}: ${candidate.filename}`);
      moved("download", 0, null);
      const upload = await downloadFile(candidate);
      total += upload.file.size;
      if (upload.file.size > CAPTURE_MAX_FILE_SIZE_BYTES || total > CAPTURE_MAX_TOTAL_SIZE_BYTES)
        throw new CaptureRecoveryError("Capture exceeds the supported size limit.");
      const checksum = await digest(await upload.file.arrayBuffer());
      const declared = await request(`/${session.item.id}/capture-files`, {
        method: "POST",
        body: JSON.stringify({
          id: candidate.id,
          filename: upload.filename,
          media_type: upload.mediaType,
          size_bytes: upload.file.size,
          sha256: checksum,
        }),
      });
      if (!declared.ok)
        throw await CaptureRecoveryError.from(
          declared,
          `PrintStash could not reserve the next file (${declared.status}). Confirmed files remain available until staging expires.`,
        );
      const slot: unknown = await declared.json();
      if (
        typeof slot !== "object" ||
        slot === null ||
        !("id" in slot) ||
        typeof slot.id !== "string" ||
        !slot.id ||
        !("source_file_id" in slot) ||
        slot.source_file_id !== candidate.id ||
        !("filename" in slot) ||
        slot.filename !== upload.filename ||
        !("sha256" in slot) ||
        slot.sha256 !== checksum ||
        !("size_bytes" in slot) ||
        slot.size_bytes !== upload.file.size ||
        !("media_type" in slot) ||
        slot.media_type !== upload.mediaType
      )
        throw new CaptureRecoveryError(
          "PrintStash returned an invalid capture slot receipt. No bytes were sent to that slot.",
        );
      progress(`Transferring ${index + 1}/${candidates.length}: ${candidate.filename}`);
      moved("upload", 0, null);
      const uploaded = await sendCaptureBytes(slot.id, upload.file, upload.mediaType);
      if (!uploaded.ok)
        throw await CaptureRecoveryError.from(
          uploaded,
          `Transfer interrupted (${uploaded.status}). Reopen this source to recover confirmed files.`,
        );
      bytesConfirmed = true;
    }
    if (images) {
      for (const [position, image] of images.entries()) {
        if (
          session.slots.some((slot) => slot.imagePosition === position && slot.state === "uploaded")
        )
          continue;
        unit = candidates.length + position;
        progress(`Downloading gallery image ${position + 1}/${images.length}`);
        moved("download", 0, null);
        const upload = await image.download(signal);
        if (
          upload.filename !== image.filename ||
          upload.file.size === 0 ||
          upload.file.size > 15 * 1024 * 1024 ||
          !["image/jpeg", "image/png", "image/webp", "image/gif"].includes(upload.mediaType)
        )
          throw new CaptureRecoveryError(
            "The provider image is unsupported or exceeds 15 MiB. Confirmed files are preserved.",
          );
        total += upload.file.size;
        if (total > CAPTURE_MAX_TOTAL_SIZE_BYTES)
          throw new CaptureRecoveryError("Capture exceeds the supported size limit.");
        const checksum = await digest(await upload.file.arrayBuffer());
        const reserved = await request(`/${session.item.id}/capture-images/${position}`, {
          method: "POST",
          body: JSON.stringify({
            id: image.id,
            filename: image.filename,
            media_type: upload.mediaType,
            size_bytes: upload.file.size,
            sha256: checksum,
          }),
        });
        if (!reserved.ok)
          throw await CaptureRecoveryError.from(
            reserved,
            `Could not reserve gallery image (${reserved.status}). Confirmed files are preserved.`,
          );
        const slot: unknown = await reserved.json();
        if (
          typeof slot !== "object" ||
          slot === null ||
          !("id" in slot) ||
          typeof slot.id !== "string" ||
          !slot.id ||
          !("image_position" in slot) ||
          slot.image_position !== position ||
          !("sha256" in slot) ||
          slot.sha256 !== checksum ||
          !("size_bytes" in slot) ||
          slot.size_bytes !== upload.file.size ||
          !("filename" in slot) ||
          slot.filename !== image.filename ||
          !("media_type" in slot) ||
          slot.media_type !== upload.mediaType ||
          !("role" in slot) ||
          slot.role !== "cover"
        )
          throw new CaptureRecoveryError("Invalid gallery slot receipt. No image bytes were sent.");
        progress(`Transferring gallery image ${position + 1}/${images.length}`);
        moved("upload", 0, null);
        const uploaded = await sendCaptureBytes(slot.id, upload.file, upload.mediaType);
        if (!uploaded.ok)
          throw await CaptureRecoveryError.from(
            uploaded,
            `Gallery transfer interrupted (${uploaded.status}). Reopen this source to recover confirmed files.`,
          );
        bytesConfirmed = true;
      }
    }
    if (coverSlot?.cover && coverSlot.state === "pending" && preparedCover) {
      progress("Transferring selected cover…");
      const uploaded = await sendCaptureBytes(
        coverSlot.cover.id,
        preparedCover.file,
        preparedCover.declaration.media_type,
      );
      if (!uploaded.ok)
        throw await CaptureRecoveryError.from(
          uploaded,
          `Cover transfer interrupted (${uploaded.status}). Confirmed model files are preserved.`,
        );
    }
    transferred();
    progress("Transfer complete. Preparing review…");
    const finalized = await request(`/${session.item.id}/capture-upload-finalize`, {
      method: "POST",
    });
    if (!finalized.ok)
      throw await CaptureRecoveryError.from(
        finalized,
        `Could not confirm review (${finalized.status}). Reopen this source to recover the capture.`,
      );
    await storage.remove(key);
    return session.item;
  } catch (error) {
    if (!bytesConfirmed && !unanswered) {
      await releaseCapture(fetchImpl, base, authorization, session.item.id);
      await storage.remove(key);
    }
    throw error;
  }
}

/**
 * Dismiss a capture that holds no confirmed bytes. Best effort: the server
 * also replaces it at the next capture of the same publication.
 */
async function releaseCapture(
  fetchImpl: typeof fetch,
  base: string,
  authorization: string,
  itemId: number,
): Promise<void> {
  try {
    await fetchImpl(`${base}/api/v1/inbox/${itemId}/capture-upload`, {
      method: "DELETE",
      headers: { Authorization: `Bearer ${authorization}` },
      signal: AbortSignal.timeout(CAPTURE_CLEANUP_TIMEOUT_MS),
    });
  } catch {
    // Keep the original failure; the server supersedes the item later.
  }
}
