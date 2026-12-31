import { snapshotLabel } from "@/components/settings/snapshots/format";
import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import type { SnapshotText } from "@/components/settings/snapshots/text";
import { snapshotFailure } from "@/components/settings/snapshots/text";
import { useAccountGuard } from "@/components/settings/use-account-guard";
import { useRestoredSession } from "@/components/settings/use-restored-session";
import type {
  PreparedSnapshot,
  SnapshotAction,
  SnapshotEnrollment,
  SnapshotEntry,
  SnapshotRepository,
  SnapshotRepositoryUpdate,
} from "@/lib/api/snapshots";
import { useAuth } from "@/lib/auth-context";
import { holdSessionExpiry } from "@/lib/auth-store";
import { parseApiError } from "@/lib/errors";
import {
  preparedSnapshotsOptions,
  repositoryIsBusy,
  snapshotEntriesOptions,
  snapshotKeys,
  snapshotOverviewOptions,
  useSnapshotCommands,
} from "@/lib/queries/settings-snapshots";
import { storageConnectionsOptions } from "@/lib/queries/settings-storage";
import { getSessionVersion } from "@/lib/session-transport";
import { subscribeImportJobCompletions } from "@/lib/task-center";
import { toast } from "@/lib/toast";
import { useSessionChange } from "@/lib/use-session-change";

export interface EnrollmentDraft {
  mode: SnapshotEnrollment["mode"];
  primary: SnapshotRepository | null;
  password: string;
  problem: string | null;
}

export type EditedRepository =
  | { kind: "allow" | "disconnect"; repository: SnapshotRepository }
  | { kind: "schedule" | "unlock"; repository: SnapshotRepository; problem: string | null };

export type Snapshots = ReturnType<typeof useSnapshots>;

const EXPORT_GONE = ["rustic_export_expired", "rustic_export_not_found", "rustic_export_missing"];

function useSnapshotReads(active: boolean) {
  const { user } = useAuth();
  const client = useQueryClient();
  const enabled = active && !!user?.is_superuser;
  const overview = useQuery({ ...snapshotOverviewOptions(), enabled });
  const prepared = useQuery({ ...preparedSnapshotsOptions(), enabled });
  const connections = useQuery({ ...storageConnectionsOptions(), enabled });
  const [chosen, setChosen] = useState<string | null>(null);
  const [offset, setOffset] = useState(0);
  const repositories = overview.data?.repositories ?? [];
  const selected = repositories.find(({ id }) => id === chosen) ?? repositories[0] ?? null;
  const entries = useQuery({
    ...snapshotEntriesOptions(selected, offset),
    enabled: enabled && !!selected?.rustic_id,
  });

  useEffect(
    () =>
      subscribeImportJobCompletions((job) => {
        if (job.kind === "backups.snapshot")
          void client.invalidateQueries({ queryKey: snapshotKeys.all });
      }),
    [client],
  );

  return {
    overview,
    prepared,
    repositories,
    connections: connections.data ?? [],
    selected,
    select: (id: string) => {
      setChosen(id);
      setOffset(0);
    },
    entries,
    offset,
    setOffset,
  };
}

function useSnapshotWork(
  text: SnapshotText | null,
  prepared: readonly PreparedSnapshot[] | undefined,
) {
  const accountCurrent = useAccountGuard();
  const commands = useSnapshotCommands();
  const restored = useRestoredSession();
  const [exportId, setExportId] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [restoreProblem, setRestoreProblem] = useState<string | null>(null);

  const target = prepared?.find(({ export_id }) => export_id === exportId) ?? null;

  function ask(id: string) {
    setExportId(id);
    setRestoreProblem(null);
    setConfirming(true);
  }

  function forget() {
    setExportId(null);
    setConfirming(false);
    setRestoreProblem(null);
  }
  useSessionChange(forget);

  async function attempt(work: (words: SnapshotText) => Promise<void>) {
    if (text === null) return;
    const session = getSessionVersion();
    try {
      await work(text);
    } catch (error) {
      if (accountCurrent(session)) toast.error(snapshotFailure(text, error));
    }
  }

  function start(
    repository: SnapshotRepository,
    action: Exclude<SnapshotAction, "export">,
    entry: SnapshotEntry | null = null,
  ) {
    return attempt(async (words) => {
      await commands.start(
        repository,
        action,
        words(`task.${action}`, { name: repository.name }),
        entry?.snapshot_id ?? null,
      );
      const copying = action === "create" && commands.isCopying(repository.id);
      toast.success(words(copying ? "done.copying" : `done.${action}`));
    });
  }

  function save(id: string) {
    return attempt(async (words) => {
      await commands.download(id);
      toast.success(words("done.download"));
    });
  }

  function prepare(
    repository: SnapshotRepository,
    entry: SnapshotEntry,
    purpose: "download" | "restore",
  ) {
    return attempt(async (words) => {
      const id = await commands.prepare(
        repository,
        entry.snapshot_id,
        words("task.export", { date: snapshotLabel(entry) }),
      );
      if (purpose === "restore") {
        ask(id);
        return;
      }
      await commands.download(id);
      toast.success(words("done.download"));
    });
  }

  async function restore() {
    if (text === null || target === null) return;
    const session = getSessionVersion();
    const endSession = holdSessionExpiry();
    setRestoreProblem(null);
    try {
      const result = await commands.restore(target.export_id);
      forget();
      restored.accept(result, session, endSession);
    } catch (error) {
      endSession();
      if (!accountCurrent(session)) return;
      const { code } = parseApiError(error);
      if (target.interrupted && (code === "rustic_export_changed" || EXPORT_GONE.includes(code))) {
        setRestoreProblem(text("problem.recovery"));
        return;
      }
      if (EXPORT_GONE.includes(code)) {
        forget();
        toast.error(text("problem.export"));
        return;
      }
      setRestoreProblem(snapshotFailure(text, error));
    }
  }

  return {
    pending: commands.pending,
    start,
    prepare,
    save,
    restoring: {
      target,
      open: confirming && target !== null,
      ask,
      close: () => setConfirming(false),
      busy: commands.pending?.kind === "restore",
      problem: restoreProblem,
      confirm: restore,
    },
    lost: restored.lost,
    acknowledge: restored.acknowledge,
  };
}

function useSnapshotEnrollment(text: SnapshotText | null) {
  const accountCurrent = useAccountGuard();
  const commands = useSnapshotCommands();
  const [draft, setDraft] = useState<EnrollmentDraft | null>(null);
  useSessionChange(() => setDraft(null));

  async function amend(work: () => Promise<Partial<EnrollmentDraft> | null>) {
    if (text === null) return;
    const session = getSessionVersion();
    try {
      const changes = await work();
      setDraft((current) => current && changes && { ...current, ...changes });
    } catch (error) {
      if (accountCurrent(session))
        setDraft((current) => current && { ...current, problem: snapshotFailure(text, error) });
    }
  }

  async function generatePassword() {
    if (commands.pending === null)
      await amend(async () => ({ password: await commands.createPassword(), problem: null }));
  }

  return {
    draft,
    busy: commands.pending?.kind === "enroll",
    generating: commands.pending?.kind === "password",
    generatePassword,
    open: (mode: SnapshotEnrollment["mode"], primary: SnapshotRepository | null = null) => {
      setDraft({ mode, primary, password: "", problem: null });
      if (mode === "create") void generatePassword();
    },
    close: () => setDraft(null),
    submit: (body: SnapshotEnrollment) =>
      amend(async () => {
        if (text === null) return null;
        setDraft((current) => current && { ...current, problem: null });
        await commands.enroll(body, text("task.enroll", { name: body.name }));
        toast.success(text(body.mode === "create" ? "done.created" : "done.opened"));
        return null;
      }),
  };
}

function useSnapshotEdits(text: SnapshotText | null) {
  const accountCurrent = useAccountGuard();
  const commands = useSnapshotCommands();
  const [edited, setEdited] = useState<EditedRepository | null>(null);
  useSessionChange(() => setEdited(null));

  async function apply(
    work: () => Promise<void>,
    done: "done.saved" | "done.opened" | "done.disconnect",
  ) {
    if (text === null) return;
    const session = getSessionVersion();
    try {
      await work();
      setEdited(null);
      toast.success(text(done));
    } catch (error) {
      if (!accountCurrent(session)) return;
      const problem = snapshotFailure(text, error);
      if (edited?.kind === "schedule" || edited?.kind === "unlock")
        setEdited({ ...edited, problem });
      else toast.error(problem);
    }
  }

  return {
    edited,
    busy: commands.pending !== null,
    ask: setEdited,
    close: () => setEdited(null),
    save: (repository: SnapshotRepository, changes: Partial<SnapshotRepositoryUpdate>) =>
      apply(async () => {
        await commands.update(repository.id, {
          revision: repository.revision,
          enabled: repository.enabled,
          automatic: repository.automatic,
          time_utc: repository.time_utc,
          ...changes,
        });
      }, "done.saved"),
    unlock: (repository: SnapshotRepository, password: string) =>
      apply(async () => {
        if (text === null) return;
        setEdited({ kind: "unlock", repository, problem: null });
        await commands.unlock(repository, password, text("task.unlock", { name: repository.name }));
      }, "done.opened"),
    disconnect: (repository: SnapshotRepository) =>
      apply(() => commands.disconnect(repository), "done.disconnect"),
  };
}

export function useSnapshots(active: boolean, text: SnapshotText | null) {
  const reads = useSnapshotReads(active);
  const work = useSnapshotWork(text, reads.prepared.data);
  const enrollment = useSnapshotEnrollment(text);
  const edits = useSnapshotEdits(text);
  const working =
    work.pending !== null || enrollment.busy || reads.repositories.some(repositoryIsBusy);
  return { reads, work, enrollment, edits, working };
}
