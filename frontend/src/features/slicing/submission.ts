import { sendBrowserSlice, stageSliceSource, startSlice, validateSlice } from "@/lib/api/slicing";
import { ApiError } from "@/lib/errors";
import { createRequestKeys } from "@/lib/request-key";
import type { FileRead } from "@/types";
import type {
  ProjectSource,
  SliceConfiguration,
  SliceInput,
  SlicePlan,
  SliceRequest,
  SliceProfile,
  SlicingEngine,
  StagedSource,
} from "@/types/slicing";
import { maxObjects, type Piece } from "./placement";
import { plateLimit } from "./sources";
import type { BrowserResult } from "./wasm/client";

const validationLifetimeMs = 4 * 60 * 1000;
export class ExpiredValidation extends Error {}

export interface Execution {
  engine: SlicingEngine;
  profile: SliceProfile;
  items: Piece[];
}

interface Ticket {
  request: SliceRequest;
  checkedAt: number;
  wasSubmitted: boolean;
  plan: SlicePlan;
  delivery?: BrowserResult;
}

export type BrowserProgress = number | "sending";

async function browserOutput(
  ticket: Ticket,
  execution: Execution | undefined,
  signal: AbortSignal,
  progress: (value: BrowserProgress) => void,
) {
  const {
    plan,
    request: { input },
  } = ticket;
  const { engine, profile } = plan;
  if (engine.execution !== "browser" && execution?.engine.execution !== "browser") return;
  if (
    !execution ||
    execution.engine.execution !== "browser" ||
    engine.execution !== "browser" ||
    engine.id !== execution.engine.id ||
    engine.binary_sha256 !== execution.engine.binary_sha256 ||
    !engine.provider_sha256 ||
    engine.provider_sha256 !== execution.engine.provider_sha256 ||
    engine.id !== input.configuration.engine_id ||
    profile.id !== execution.profile.id ||
    profile.sha256 !== execution.profile.sha256 ||
    profile.id !== input.configuration.profile_id ||
    profile.sha256 !== input.configuration.profile_sha256 ||
    plan.source_sha256 !== input.source_sha256 ||
    plan.source_file_id !== input.source_file_id ||
    plan.design_version_id !== input.design_version_id ||
    plan.model_id !== input.model_id
  )
    throw new ApiError(409, "slicing_stale", "");
  if (!ticket.delivery) {
    progress(0);
    const { sliceInBrowser } = await import("./wasm/client");
    signal.throwIfAborted();
    ticket.delivery = await sliceInBrowser({
      items: execution.items,
      profile,
      settings: input.configuration.settings,
      signal,
      progress,
    });
    signal.throwIfAborted();
  }
  progress("sending");
  return ticket.delivery;
}

export function submission() {
  const keys = createRequestKeys();
  let staged = new WeakMap<File, StagedSource>();
  let ticket: Ticket | null = null;
  let dispatched = false;
  function settle(code?: string) {
    dispatched = false;
    keys.settle();
    ticket = null;
    if (code === "slicing_expired" || code === "slicing_invalid_source") staged = new WeakMap();
  }
  async function send(
    file: FileRead,
    configuration: SliceConfiguration,
    files: File[],
    run: boolean,
    signal: AbortSignal,
    project: ProjectSource | undefined,
    execution: Execution | undefined,
    progress: (value: BrowserProgress) => void,
  ) {
    dispatched = false;
    if (
      (project && files.length > 0) ||
      files.length >= maxObjects ||
      file.size_bytes + files.reduce((sum, source) => sum + source.size, 0) > plateLimit
    )
      throw new ApiError(422, "slicing_invalid_plate", "");
    const extras: StagedSource[] = [];
    for (const source of files) {
      const stagedFile =
        staged.get(source) ?? (await stageSliceSource(file.model_id, source, signal));
      signal.throwIfAborted();
      staged.set(source, stagedFile);
      extras.push(stagedFile);
    }
    const input: SliceInput = {
      model_id: file.model_id,
      design_version_id: file.design_version_id,
      source_file_id: file.id,
      source_sha256: file.sha256,
      configuration,
      ...(project && { project }),
      extras,
    };
    const intent = JSON.stringify(input);
    const idempotency_key = keys.keyFor(intent);
    if (!run || ticket?.request.idempotency_key !== idempotency_key) {
      const checkedAt = Date.now();
      const { plan, validation_token } = await validateSlice(input, signal);
      signal.throwIfAborted();
      ticket = {
        plan,
        request: { input, validation_token, idempotency_key },
        checkedAt,
        wasSubmitted: false,
      };
      if (!run) return { warnings: plan.warnings };
    }
    const age = Date.now() - ticket.checkedAt;
    if (!ticket.wasSubmitted && (age < 0 || age >= validationLifetimeMs)) {
      ticket = null;
      throw new ExpiredValidation();
    }
    const output = await browserOutput(ticket, execution, signal, progress);
    signal.throwIfAborted();
    ticket.wasSubmitted = true;
    dispatched = true;
    const receipt = output
      ? await sendBrowserSlice(ticket.request, output, signal)
      : await startSlice(ticket.request, signal);
    settle();
    return { receipt };
  }
  return { send, settle, submitted: () => dispatched };
}
