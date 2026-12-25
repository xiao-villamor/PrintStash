import { Eraser, ShieldCheck } from "lucide-react";
import { formatBytes, formatDateTime } from "@/components/settings/settings-format";
import {
  cleanupStatusMessage,
  gcCandidateName,
  gcResourceKind,
} from "@/components/settings/trash-format";
import type { TrashCleanup } from "@/components/settings/use-trash-cleanup";
import type { TrashItems } from "@/components/settings/use-trash-items";
import {
  SETTINGS_BUTTON as BTN_SECONDARY,
  SETTINGS_BUTTON_PRIMARY as BTN_PRIMARY,
  SETTINGS_FIELD as INPUT,
} from "@/components/settings-controls";
import { formatNumber } from "@/lib/format";
import { useI18n, useUiLocale, type MessageKey } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { TrashRow } from "@/lib/queries/settings-trash";
import { cn } from "@/lib/utils";
import type { TrashPurgeRead } from "@/types";

type CleanupPlan = NonNullable<TrashCleanup["plan"]>;

const cleanupStates = {
  preview: "Preview ready",
  quarantined: "Recovery period",
  finalizing: "Cleanup in progress",
  completed: "Cleanup complete",
  aborted: "Review dismissed",
  blocked: "Cleanup blocked",
} as const satisfies Record<CleanupPlan["state"], MessageKey>;

function PurgeResult({ result: trashPurgeResult }: { result: TrashPurgeRead }) {
  const { t } = useI18n();
  return (
    <div
      role="status"
      aria-live="polite"
      className={cn(
        "border-t border-border px-4 py-3 text-xs sm:px-5",
        (trashPurgeResult.storage_cleanup_status ?? "completed") === "completed"
          ? "text-foreground"
          : "settings-status text-xs",
      )}
    >
      {cleanupStatusMessage(t, trashPurgeResult)}
    </div>
  );
}

function PlanSummary({ plan: gcPlan }: { plan: CleanupPlan }) {
  useUiLocale();
  return (
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0 space-y-1">
        <h2 className="text-sm font-semibold">{uiText("Trash cleanup")}</h2>
        <p role="status" className="text-sm text-muted-foreground">
          {gcPlan.state === "preview" && gcPlan.resource_count === 0
            ? uiText(
                gcPlan.candidate_pool_count === 0
                  ? "No expired items were found."
                  : "No expired items fit within the cleanup limits.",
              )
            : uiText(cleanupStates[gcPlan.state])}
        </p>
        {gcPlan.resource_count > 0 && (
          <p className="text-sm text-muted-foreground">
            {uiText("{value1} of {value2} expired items in this batch · {value3}", {
              value1: formatNumber(gcPlan.resource_count),
              value2: formatNumber(gcPlan.candidate_pool_count),
              value3: String(formatBytes(gcPlan.size_bytes)),
            })}
          </p>
        )}
      </div>
      {gcPlan.resource_count > 0 && (
        <span className="settings-status">
          {gcPlan.backup_id ? uiText("backup verified") : uiText("Awaiting backup verification")}
        </span>
      )}
    </div>
  );
}

function PlanApproval({
  plan: gcPlan,
  cleanup,
  items: trashItems,
}: {
  plan: CleanupPlan;
  cleanup: TrashCleanup;
  items: TrashRow[];
}) {
  useUiLocale();
  return (
    <div className="mt-4 space-y-3">
      {gcPlan.items.length > 0 && (
        <ul
          aria-label={uiText("Items in this cleanup preview")}
          className="max-h-48 divide-y divide-border overflow-auto rounded-md border border-border"
        >
          {gcPlan.items.map((candidate) => {
            const row = trashItems.find(
              (item) =>
                item.id === candidate.resource_id &&
                gcResourceKind(item) === candidate.resource_kind,
            );
            return (
              <li key={candidate.id} className="flex justify-between gap-3 px-3 py-2 text-sm">
                <span className="min-w-0 break-words">
                  {row?.name ?? gcCandidateName(candidate.resource_kind, candidate.resource_id)}
                </span>
                <span className="shrink-0 text-muted-foreground">
                  {formatBytes(candidate.size_bytes)}
                </span>
              </li>
            );
          })}
        </ul>
      )}
      <div className="space-y-1.5">
        <label htmlFor="cleanup-approval-code" className="block text-sm font-medium">
          {uiText("Cleanup approval code")}
        </label>
        <code className="block break-all rounded-md border border-border bg-field-surface px-3 py-2 text-xs">
          {gcPlan.digest}
        </code>
        <p className="text-sm text-muted-foreground">
          {uiText(
            "Paste this code to approve the exact list above. PrintStash checks storage and a recent independent S3 backup before starting the recovery period.",
          )}
        </p>
        <input
          className={INPUT}
          id="cleanup-approval-code"
          placeholder={uiText("Paste the approval code")}
          value={cleanup.digest}
          disabled={cleanup.held}
          onChange={(event) => cleanup.setDigest(event.target.value.trim())}
        />
      </div>
    </div>
  );
}

function PlanActions({ plan: gcPlan, cleanup }: { plan: CleanupPlan; cleanup: TrashCleanup }) {
  useUiLocale();
  return (
    <div className="mt-3 flex flex-wrap justify-end gap-2">
      {gcPlan.state === "preview" && gcPlan.resource_count > 0 && (
        <button
          type="button"
          className={BTN_PRIMARY}
          disabled={cleanup.held || cleanup.digest !== gcPlan.digest}
          onClick={cleanup.approve}
        >
          <ShieldCheck className="h-3.5 w-3.5" />
          {uiText("Verify backup and quarantine")}
        </button>
      )}
      {gcPlan.state === "quarantined" && (
        <button
          type="button"
          className={BTN_PRIMARY}
          disabled={cleanup.held || !gcPlan.quarantine_until || !cleanup.recovered}
          onClick={cleanup.finalize}
        >
          <Eraser className="h-3.5 w-3.5" />
          {uiText("Reverify and finalize")}
        </button>
      )}
      {["preview", "quarantined"].includes(gcPlan.state) && (
        <button
          type="button"
          className={BTN_SECONDARY}
          disabled={cleanup.held}
          onClick={cleanup.abort}
        >
          {uiText(gcPlan.resource_count === 0 ? "Dismiss review" : "Abort plan")}
        </button>
      )}
    </div>
  );
}

/** The cleanup plan under review, and what the last purge left in storage. */
export function TrashCleanupPlan({ trash, cleanup }: { trash: TrashItems; cleanup: TrashCleanup }) {
  useUiLocale();
  const { plan: gcPlan } = cleanup;
  return (
    <>
      {trash.purge.result && <PurgeResult result={trash.purge.result} />}
      {gcPlan && (
        <section
          aria-label={uiText("Trash cleanup")}
          className="rounded-lg border border-border bg-card px-4 py-4 sm:px-5"
        >
          <PlanSummary plan={gcPlan} />
          {gcPlan.state === "preview" && gcPlan.resource_count > 0 && (
            <PlanApproval plan={gcPlan} cleanup={cleanup} items={trash.items} />
          )}
          {gcPlan.state === "quarantined" && gcPlan.quarantine_until && (
            <p className="mt-3 text-xs text-muted-foreground">
              {uiText(
                "Recovery quarantine ends {value1}. The plan and backup are reverified before final deletion.",
                { value1: String(formatDateTime(gcPlan.quarantine_until) ?? "") },
              )}
            </p>
          )}
          {gcPlan.last_error && (
            <p className="mt-3 text-xs text-destructive">{gcPlan.last_error}</p>
          )}
          <PlanActions plan={gcPlan} cleanup={cleanup} />
        </section>
      )}
    </>
  );
}
