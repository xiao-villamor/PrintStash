import { useEffect, useState, type Dispatch, type SetStateAction } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { getSessionVersion } from "@/lib/session-transport";
import { useCommandLifecycle } from "@/lib/use-command-lifecycle";
import { useLatest } from "@/lib/use-latest";
import type { FileRead } from "@/types";
import type {
  ProjectSource,
  SliceProfile,
  SliceStatus,
  SliceTarget,
  SlicingEngine,
} from "@/types/slicing";
import { currentSlots } from "./part-policy";
import { activePlate, changePlate, snapshot, switchPlate, type PlateBook } from "./plate-book";
import { previewable, running, statusKey } from "./queries";
import { sameSource } from "./sources";
import type { SliceText } from "./text";
import { useCommands } from "./use-commands";

interface Options {
  file: FileRead;
  project?: ProjectSource;
  text: SliceText;
  engine: SlicingEngine;
  profile: SliceProfile;
  target: SliceTarget;
  spoolId: number | null;
  book: PlateBook;
  setBook: Dispatch<SetStateAction<PlateBook>>;
  setShowOutput: (show: boolean) => void;
  onSelect: (id: string | null) => void;
  result: SliceStatus | null;
  error: Error | null;
  ready: boolean;
  problem: string | null;
}

interface Sequence {
  numbers: number[];
  index: number;
  controller: AbortController;
  waiting?: { id: string; resolve: (status: SliceStatus | null) => void };
  stopping: boolean;
}

async function awaitWorkspaceStatus(step: Sequence, id: string, update: (value: Sequence) => void) {
  const { signal } = step.controller;
  if (signal.aborted) return null;
  const { promise, resolve } = Promise.withResolvers<SliceStatus | null>();
  const stop = () => resolve(null);
  signal.addEventListener("abort", stop, { once: true });
  try {
    update({ ...step, waiting: { id, resolve } });
    return await promise;
  } finally {
    signal.removeEventListener("abort", stop);
  }
}

function configuration(book: PlateBook, { target, spoolId, engine, profile }: Options) {
  const { files, ...plates } = snapshot(book);
  return {
    files,
    input: {
      ...target,
      spool_id: target.feed_id ? spoolId : null,
      engine_id: engine.id,
      provider_sha256: engine.provider_sha256,
      profile_id: profile.id,
      profile_sha256: profile.sha256,
      ...plates,
      ...(plates.filaments && { filaments: currentSlots(plates.filaments, profile) }),
    },
  };
}

function matches(options: Options, number: number, status: SliceStatus) {
  const { file, engine, profile, target, spoolId } = options;
  const { configuration: received } = status.plan;
  return (
    sameSource(file, status) &&
    received.plate_number === number &&
    received.engine_id === engine.id &&
    received.provider_sha256 === engine.provider_sha256 &&
    received.profile_id === profile.id &&
    received.profile_sha256 === profile.sha256 &&
    received.printer_id === target.printer_id &&
    received.feed_id === target.feed_id &&
    received.spool_id === (target.feed_id ? spoolId : null) &&
    received.filament_profile_id === target.filament_profile_id
  );
}

export function usePlateJobs(options: Options) {
  const {
    file,
    text,
    project,
    engine,
    profile,
    book,
    setBook,
    setShowOutput,
    onSelect,
    result,
    error,
    ready,
    problem,
  } = options;
  const [sequence, setSequence] = useState<Sequence | null>(null);
  const client = useQueryClient();
  const commands = useCommands(
    file,
    text,
    (receipt) => {
      setBook((current) => changePlate(current, { request: receipt.id }));
      setShowOutput(true);
      onSelect(receipt.id);
    },
    project,
  );
  const { request } = activePlate(book);
  const active = running(result);
  const pending = Boolean(request && !result && !error);
  const locked = !!sequence || !!commands.busy || active || pending;
  const canRun = !locked && ready;
  const available = !sequence && previewable(result);
  function send(selected: PlateBook, run: boolean, all: boolean) {
    const { input, files } = configuration(selected, options);
    const { items } = activePlate(selected).history.present;
    return commands.submit(
      input,
      files,
      run,
      { engine, profile, items },
      all ? (receipt) => matches(options, selected.selected, receipt) : undefined,
    );
  }
  function submit(run: boolean) {
    if (canRun) void send(book, run, false);
  }
  const lifecycle = useCommandLifecycle({ onSessionChange: () => setSequence(null) });
  const latest = useLatest({ options, commands, send });
  const waiting = sequence?.waiting;
  useEffect(() => {
    if (!waiting) return;
    if (error) waiting.resolve(null);
    else if (result?.id === waiting.id && !running(result)) waiting.resolve(result);
  }, [waiting, result, error]);

  async function startAll() {
    if (!canRun || problem || book.plates.length < 2 || lifecycle.isBusy()) return;
    const session = getSessionVersion();
    const controller = lifecycle.begin();
    const current = () => lifecycle.owns(controller) && lifecycle.isCurrent(session);
    const numbers = book.plates.map((p) => p.number);
    try {
      for (const [index, number] of numbers.entries()) {
        const { options: next, send } = latest.current;
        const selected = switchPlate(next.book, number);
        if (!next.ready || next.problem || selected.selected !== number) return;
        const step = { numbers, index, controller, stopping: false };
        setSequence(step);
        setShowOutput(false);
        setBook(selected);
        const receipt = await send(selected, true, true);
        if (!current()) return;
        if (!receipt) {
          latest.current.options.onSelect(activePlate(selected).request);
          return;
        }
        const done = await awaitWorkspaceStatus(step, receipt.id, setSequence);
        if (!current()) return;
        const { options: live, commands } = latest.current;
        if (controller.signal.aborted) {
          if (running(live.result?.id === receipt.id ? live.result : receipt))
            commands.cancel(receipt.id);
          return;
        }
        if (!done || !previewable(done) || !matches(live, number, done)) return;
      }
    } finally {
      if (lifecycle.end(controller)) setSequence(null);
    }
  }

  function cancelAll() {
    if (!sequence || sequence.stopping) return;
    if (commands.abortSubmission()) {
      lifecycle.abort();
      setSequence(null);
      onSelect(request);
    } else {
      setSequence({ ...sequence, stopping: true });
      sequence.controller.abort();
    }
  }

  const previews = book.plates
    .filter((plate) => {
      if (!plate.request) return false;
      const status = client.getQueryData<SliceStatus>(statusKey(plate.request));
      return previewable(status) && status?.plan.configuration.plate_number === plate.number;
    })
    .map((p) => p.number);
  return {
    commands,
    locked,
    active,
    canRun,
    available,
    submit,
    startAll,
    cancelAll,
    sequence,
    problem,
    previews,
  };
}
