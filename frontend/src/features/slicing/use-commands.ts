import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { cancelSlice, saveSlice, sliceGcodePath } from "@/lib/api/slicing";
import { getAuthenticatedBlob, saveBlob } from "@/lib/api/request";
import { ApiError, isUnknownOutcome, userMessage } from "@/lib/errors";
import { libraryWrite } from "@/lib/library-changes";
import { queryKeys } from "@/lib/query-client";
import { getSessionVersion } from "@/lib/session-transport";
import { ExpiredValidation, submission, type Execution, type BrowserProgress } from "./submission";
import { useCommandLifecycle } from "@/lib/use-command-lifecycle";
import type { FileRead } from "@/types";
import type { ProjectSource, SliceConfiguration, SliceStatus } from "@/types/slicing";
import { historyKey, statusKey } from "./queries";
import { atPose, origin, type Piece } from "./placement";
import { localSource } from "./sources";
import type { SliceText } from "./text";

type Command = "validate" | "submit" | "cancel" | "save" | "add" | "export";
type State =
  | { kind: "idle" }
  | { kind: "working"; command: Command; progress?: BrowserProgress }
  | { kind: "error"; message: string }
  | { kind: "validated"; warnings: string[] };

export function useCommands(
  file: FileRead,
  text: SliceText,
  onSubmit: (status: SliceStatus) => void,
  project?: ProjectSource,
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

  async function perform<T>(
    command: Command,
    operation: (signal: AbortSignal) => Promise<() => T>,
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
        return apply();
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

  function submit(
    configuration: SliceConfiguration,
    files: File[],
    run: boolean,
    execution?: Execution,
    accept?: (status: SliceStatus) => boolean,
  ) {
    return perform(run ? "submit" : "validate", async (signal) => {
      const result = await request.send(
        file,
        configuration,
        files,
        run,
        signal,
        project,
        execution,
        (progress) => {
          if (!signal.aborted) setState({ kind: "working", command: "submit", progress });
        },
      );
      if (result.receipt && accept && !accept(result.receipt)) {
        void client.invalidateQueries({ queryKey: historyKey(file.model_id) });
        throw new ApiError(409, "slicing_stale", "");
      }
      return () => {
        if (result.receipt) {
          publish(result.receipt);
          onSubmit(result.receipt);
        } else setState({ kind: "validated", warnings: result.warnings });
        return result.receipt;
      };
    });
  }
  function abortSubmission() {
    if (busy !== "submit" || !lifecycle.isBusy() || request.submitted()) return false;
    lifecycle.abort();
    request.settle();
    setState({ kind: "idle" });
    return true;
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
      return () =>
        saveBlob(blob, file.original_filename.replace(/\.(?:stl|3mf|step|stp)$/i, "") + ".gcode");
    });
  }
  return { state, busy, clear, submit, cancel, abortSubmission, save, add, download };
}
