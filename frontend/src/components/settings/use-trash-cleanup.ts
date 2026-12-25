import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAccountGuard } from "@/components/settings/use-account-guard";
import type { TrashOperation } from "@/components/settings/use-trash-operation";
import { useAuth } from "@/lib/auth-context";
import { onAuthChange } from "@/lib/auth-store";
import { parseApiInstant } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { accessDenied } from "@/lib/queries/settings-access";
import { settingsGcOptions } from "@/lib/queries/settings-trash";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";

export type TrashCleanup = ReturnType<typeof useTrashCleanup>;

function useDeadlineReached(deadline: string | null): boolean {
  const [reachedDeadline, setReachedDeadline] = useState<string | null>(null);

  useEffect(() => {
    const instant = parseApiInstant(deadline);
    if (!deadline || !instant) return;
    let timer: number;
    const poll = () => {
      const remaining = instant.getTime() - Date.now();
      if (remaining <= 0) {
        setReachedDeadline(deadline);
        return;
      }
      timer = window.setTimeout(poll, Math.min(remaining, 60_000));
    };
    timer = window.setTimeout(poll, 0);
    return () => window.clearTimeout(timer);
  }, [deadline]);

  return deadline !== null && reachedDeadline === deadline;
}

/** The reviewed plan that deletes expired entries for good, from its preview to its end. */
export function useTrashCleanup(shown: boolean, { command, busy, setBusy }: TrashOperation) {
  const { user } = useAuth();
  const accountCurrent = useAccountGuard();
  const gcRead = useQuery({
    ...settingsGcOptions(),
    enabled: !!user?.is_superuser && shown,
  });
  const gcPlan =
    user?.is_superuser && !(gcRead.isError && accessDenied(gcRead.error))
      ? (gcRead.data ?? null)
      : null;
  const gcQuarantineReady = useDeadlineReached(
    gcPlan?.state === "quarantined" ? (gcPlan.quarantine_until ?? null) : null,
  );
  const [gcDigestConfirmation, setGcDigestConfirmation] = useState("");
  const [purgeExpiredOpen, setPurgeExpiredOpen] = useState(false);
  useEffect(() => onAuthChange(() => setGcDigestConfirmation("")), []);

  async function createExpiredGcPreview() {
    if (!user?.is_superuser || gcRead.isError || gcRead.isPending || busy !== null) return;
    const session = getSessionVersion();
    setPurgeExpiredOpen(false);
    setBusy("gc");
    try {
      const receipt = await command.run({ kind: "preview", session });
      if (!accountCurrent(session)) return;
      if (receipt.kind !== "plan") throw new Error("Expected a GC plan receipt");
      setGcDigestConfirmation("");
      if (receipt.plan.resource_count > 0) {
        toast.success(
          uiText("gc.previewCreated", {
            value1: String(receipt.plan.resource_count),
            count: receipt.plan.resource_count,
          }),
        );
      }
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setBusy(null);
    }
  }

  async function approveExpiredGcPlan() {
    if (!gcPlan || gcPlan.resource_count === 0 || gcRead.isError || busy !== null) return;
    const session = getSessionVersion();
    setBusy("gc");
    try {
      await command.run({
        kind: "approve",
        plan: gcPlan,
        digest: gcDigestConfirmation,
        session,
      });
      if (!accountCurrent(session)) return;
      setGcDigestConfirmation("");
      toast.success(uiText("Backup verified. The plan is now in its recovery quarantine."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setBusy(null);
    }
  }

  async function abortExpiredGcPlan() {
    if (!gcPlan || gcRead.isError || busy !== null) return;
    const session = getSessionVersion();
    setBusy("gc");
    try {
      await command.run({ kind: "abort", plan: gcPlan, session });
      if (!accountCurrent(session)) return;
      setGcDigestConfirmation("");
      toast.success(uiText("Cleanup review dismissed. Items remain in Trash."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setBusy(null);
    }
  }

  async function finalizeExpiredGcPlan() {
    if (!gcPlan || gcRead.isError || busy !== null) return;
    const session = getSessionVersion();
    setBusy("gc");
    try {
      await command.run({ kind: "finalize", plan: gcPlan, session });
      if (accountCurrent(session))
        toast.success(uiText("GC plan finalized after all safety evidence was reverified."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setBusy(null);
    }
  }

  return {
    read: gcRead,
    plan: gcPlan,
    recovered: gcQuarantineReady,
    held: gcRead.isError || gcRead.isPending || busy === "gc",
    running: busy === "gc",
    open: gcPlan !== null && ["preview", "quarantined", "finalizing"].includes(gcPlan.state),
    digest: gcDigestConfirmation,
    setDigest: setGcDigestConfirmation,
    confirming: purgeExpiredOpen,
    setConfirming: setPurgeExpiredOpen,
    preview: createExpiredGcPreview,
    approve: approveExpiredGcPlan,
    abort: abortExpiredGcPlan,
    finalize: finalizeExpiredGcPlan,
  };
}
