import { useState } from "react";
import {
  cleanupFailure,
  previewFailure,
  type RetentionText,
} from "@/components/settings/snapshot-retention/text";
import { useAccountGuard } from "@/components/settings/use-account-guard";
import type { RetentionCleanup } from "@/lib/api/snapshot-retention";
import type { SnapshotRepository } from "@/lib/api/snapshots";
import { formatNumber } from "@/lib/format";
import { useRetentionCommands, type RetentionPlan } from "@/lib/queries/snapshot-retention";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import { useLatest } from "@/lib/use-latest";
import { useSessionChange } from "@/lib/use-session-change";

export const PERIODS = ["daily", "weekly", "monthly"] as const;

const DEFAULT_POLICY = { daily: "7", weekly: "4", monthly: "12" };

export type RetentionOutcome =
  | { kind: "removed"; message: string }
  | { kind: "freed"; message: string; markedBytes: number }
  | { kind: "failed"; message: string };

export type Retention = ReturnType<typeof useRetention>;

export function useRetention(repository: SnapshotRepository, text: RetentionText | null) {
  const accountCurrent = useAccountGuard();
  const commands = useRetentionCommands();
  const [open, setOpen] = useState(false);
  const shown = useLatest(open);
  const [draft, setDraft] = useState(DEFAULT_POLICY);
  const [plan, setPlan] = useState<RetentionPlan | null>(null);
  const [outcome, setOutcome] = useState<RetentionOutcome | null>(null);
  const [confirming, setConfirming] = useState<RetentionCleanup | null>(null);
  const { name } = repository;

  function startOver() {
    setPlan(null);
    setConfirming(null);
    setOutcome(null);
  }
  useSessionChange(() => {
    startOver();
    setOpen(false);
  });

  function finish(result: RetentionOutcome) {
    startOver();
    setOutcome(result);
    if (shown.current) return;
    if (result.kind === "failed") toast.error(result.message);
    else toast.success(result.message);
  }

  async function preview() {
    if (text === null || commands.pending !== null) return;
    const session = getSessionVersion();
    startOver();
    const policy = {
      daily: Number(draft.daily),
      weekly: Number(draft.weekly),
      monthly: Number(draft.monthly),
    };
    try {
      setPlan(await commands.preview(repository, policy, text("task.preview", { name })));
      if (!shown.current) toast.success(text("ready", { name }));
    } catch (error) {
      if (accountCurrent(session)) finish({ kind: "failed", message: previewFailure(text, error) });
    }
  }

  async function cleanUp(action: RetentionCleanup) {
    if (text === null || plan === null || commands.pending !== null) return;
    const session = getSessionVersion();
    setConfirming(null);
    try {
      if (action === "forget") {
        const removed = await commands.forget(plan, text("task.forget", { name }));
        finish({ kind: "removed", message: text("done.forget", { count: formatNumber(removed) }) });
      } else {
        const markedBytes = await commands.prune(plan, text("task.prune", { name }));
        finish({ kind: "freed", message: text("done.prune", { name }), markedBytes });
      }
    } catch (error) {
      if (accountCurrent(session)) finish({ kind: "failed", message: cleanupFailure(text, error) });
    }
  }

  return {
    open,
    show: () => setOpen(true),
    close: () => {
      setConfirming(null);
      setOpen(false);
    },
    pending: commands.pending,
    draft,
    edit: (period: (typeof PERIODS)[number], value: string) =>
      setDraft((current) => ({ ...current, [period]: value })),
    plan,
    outcome,
    startOver,
    preview,
    confirming,
    ask: setConfirming,
    cleanUp,
  };
}
