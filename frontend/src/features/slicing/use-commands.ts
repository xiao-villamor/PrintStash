import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  cancelSlice,
  saveSlice,
  sliceGcodePath,
  stageSliceSource,
  startSlice,
  validateSlice,
} from "@/lib/api/slicing";
import { getAuthenticatedBlob, saveBlob } from "@/lib/api/request";
import { ApiError, isUnknownOutcome, userMessage } from "@/lib/errors";
import { libraryWrite } from "@/lib/library-changes";
import { queryKeys } from "@/lib/query-client";
import { getSessionVersion } from "@/lib/session-transport";
import { createRequestKeys } from "@/lib/request-key";
import { useCommandLifecycle } from "@/lib/use-command-lifecycle";
import type { FileRead } from "@/types";
import type {
  SliceConfiguration,
  SliceInput,
  SliceRequest,
  SliceStatus,
  StagedSource,
} from "@/types/slicing";
import { historyKey, statusKey } from "./queries";
import { atPose, maxObjects, origin, type Piece } from "./placement";
import { localSource, plateLimit } from "./sources";
import type { SliceText } from "./text";

type Command = "validate" | "submit" | "cancel" | "save" | "add" | "export";
type State =
  | { kind: "idle" }
  | { kind: "working"; command: Command }
  | { kind: "error"; message: string }
  | { kind: "validated"; warnings: string[] };

const validationLifetimeMs = 4 * 60 * 1000;
class ExpiredValidation extends Error {}

function submission() {
  const keys = createRequestKeys();
  let staged = new WeakMap<File, StagedSource>();
  let ticket: { request: SliceRequest; checkedAt: number; submitted: boolean } | null = null;
  function settle(code?: string) {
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
  ) {
    if (
      files.length >= maxObjects ||
      file.size_bytes + files.reduce((sum, source) => sum + source.size, 0) > plateLimit
    )
      throw new ApiError(422, "slicing_invalid_plate", "");
    const extras: StagedSource[] = [];
    for (const source of files) {
      const stagedFile =
        staged.get(source) ?? (await stageSliceSource(file.model_id, source, signal));
      staged.set(source, stagedFile);
      extras.push(stagedFile);
    }
    const input: SliceInput = {
      model_id: file.model_id,
      design_version_id: file.design_version_id,
      source_file_id: file.id,
      source_sha256: file.sha256,
      configuration,
      extras,
    };
    const intent = JSON.stringify(input);
    const idempotency_key = keys.keyFor(intent);
    if (!run || ticket?.request.idempotency_key !== idempotency_key) {
      const checkedAt = Date.now();
      const { plan, validation_token } = await validateSlice(input, signal);
      ticket = {
        request: { input, validation_token, idempotency_key },
        checkedAt,
        submitted: false,
      };
      if (!run) return { warnings: plan.warnings };
    }
    const age = Date.now() - ticket.checkedAt;
    if (!ticket.submitted && (age < 0 || age >= validationLifetimeMs)) {
      ticket = null;
      throw new ExpiredValidation();
    }
    ticket.submitted = true;
    const receipt = await startSlice(ticket.request, signal);
    settle();
    return { receipt };
  }
  return { send, settle, submitted: () => ticket?.submitted === true };
}

export function useCommands(
  file: FileRead,
  text: SliceText,
  onSubmit: (status: SliceStatus) => void,
) {
  const client = useQueryClient();
  const lifecycle = useCommandLifecycle();
  const [request] = useState(submission);
  const [state, setState] = useState<State>({ kind: "idle" });
  const busy = state.kind === "working" ? state.command : null;
  function clear() {
    if (!lifecycle.isBusy()) setState({ kind: "idle" });
  }

  function publish(receipt: SliceStatus) {
    void client.cancelQueries({ queryKey: statusKey(receipt.id) });
    client.setQueryData(statusKey(receipt.id), receipt);
    void client.invalidateQueries({ queryKey: historyKey(file.model_id) });
  }

  async function perform(
    command: Command,
    operation: (signal: AbortSignal) => Promise<() => void>,
  ) {
    if (lifecycle.isBusy()) return;
    const controller = lifecycle.begin();
    const session = getSessionVersion();
    const current = () => lifecycle.owns(controller) && lifecycle.isCurrent(session);
    setState({ kind: "working", command });
    try {
      const apply = await operation(controller.signal);
      if (current()) {
        setState({ kind: "idle" });
        apply();
      }
    } catch (error) {
      if (!current()) return;
      const uncertain =
        (command === "save" || (command === "submit" && request.submitted())) &&
        isUnknownOutcome(error) &&
        !(
          error instanceof ApiError &&
          (error.code.startsWith("slicing_") || error.code === "storage_capacity_exceeded")
        );
      if ((command === "validate" || command === "submit") && !uncertain)
        request.settle(error instanceof ApiError ? error.code : undefined);
      const message =
        error instanceof ExpiredValidation
          ? text("validationExpired")
          : error instanceof RangeError
            ? text("badMesh")
            : uncertain
              ? text("unconfirmed")
              : userMessage(error);
      setState({ kind: "error", message });
      if (error instanceof ApiError && error.code === "slicing_spool_changed") {
        void client.invalidateQueries({ queryKey: ["slicing", "profiles"] });
      }
      if (uncertain) void client.invalidateQueries({ queryKey: historyKey(file.model_id) });
    } finally {
      lifecycle.end(controller);
    }
  }

  function submit(configuration: SliceConfiguration, files: File[], run: boolean) {
    void perform(run ? "submit" : "validate", async (signal) => {
      const result = await request.send(file, configuration, files, run, signal);
      return () => {
        if (result.receipt) {
          publish(result.receipt);
          onSubmit(result.receipt);
        } else setState({ kind: "validated", warnings: result.warnings });
      };
    });
  }
  function cancel(id: string) {
    void perform("cancel", async (signal) => {
      const receipt = await cancelSlice(id, signal);
      return () => publish(receipt);
    });
  }
  function save(id: string, label: string) {
    void perform("save", async (signal) => {
      try {
        const receipt = await libraryWrite(client, { kind: "ingest" }, () =>
          saveSlice(id, label.trim() || null, signal),
        );
        return () => publish(receipt);
      } finally {
        if (!signal.aborted) {
          void client.invalidateQueries({ queryKey: queryKeys.model(file.model_id) });
          void client.invalidateQueries({ queryKey: statusKey(id) });
        }
      }
    });
  }
  function add(file: File, append: (piece: Piece) => void) {
    void perform("add", async (signal) => {
      const item = atPose(await localSource(file, signal), origin);
      return () => append(item);
    });
  }
  function download(slice: SliceStatus) {
    void perform("export", async (signal) => {
      const blob = await getAuthenticatedBlob(sliceGcodePath(slice), signal);
      if (!blob.size) throw new ApiError(422, "slicing_failed", "");
      return () => saveBlob(blob, file.original_filename.replace(/\.stl$/i, "") + ".gcode");
    });
  }
  return { state, busy, clear, submit, cancel, save, add, download };
}
