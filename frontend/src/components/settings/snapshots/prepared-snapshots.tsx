import { snapshotLabel } from "@/components/settings/snapshots/format";
import { TriangleAlert } from "lucide-react";
import { SettingsBanner } from "@/components/settings/settings-banner";
import type { SnapshotText } from "@/components/settings/snapshots/text";
import type { Snapshots } from "@/components/settings/snapshots/use-snapshots";
import { formatBytes, formatDateTime } from "@/components/settings/settings-format";
import { SettingsCard } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import type { PreparedSnapshot } from "@/lib/api/snapshots";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";

/** PrintStash accepts no other change until this is done, so it leads the page. */
export function InterruptedRestoreBanner({
  snapshots,
  text,
}: {
  snapshots: Snapshots;
  text: SnapshotText;
}) {
  const { reads, work } = snapshots;
  const stopped = reads.prepared.data?.find(({ interrupted }) => interrupted);
  if (!stopped) return null;
  return (
    <SettingsBanner
      icon={TriangleAlert}
      tone="warning"
      live
      title={text("interrupted.title")}
      detail={text("interrupted.detail", { date: snapshotLabel(stopped) })}
    >
      <Button
        size="sm"
        disabled={work.pending !== null}
        onClick={() => work.restoring.ask(stopped.export_id)}
      >
        {text("interrupted.action")}
      </Button>
    </SettingsBanner>
  );
}

function PreparedRow({
  snapshot,
  snapshots,
  text,
}: {
  snapshot: PreparedSnapshot;
  snapshots: Snapshots;
  text: SnapshotText;
}) {
  const { work } = snapshots;
  const { pending } = work;
  const facts = [
    snapshot.repository_name,
    formatBytes(snapshot.size_bytes),
    text("prepared.until", { date: formatDateTime(snapshot.expires_at) }),
  ];
  return (
    <li className="settings-list-row flex-wrap">
      <div className="min-w-0">
        <p className="text-sm font-medium">{snapshotLabel(snapshot)}</p>
        <p className="text-field break-words text-muted-foreground">
          {facts.filter((fact) => fact !== null).join(" · ")}
        </p>
      </div>
      <div className="flex shrink-0 gap-2">
        <Button
          variant="outline"
          size="sm"
          loading={pending?.kind === "download" && pending.exportId === snapshot.export_id}
          disabled={pending !== null}
          onClick={() => void work.save(snapshot.export_id)}
        >
          {uiText("Download")}
        </Button>
        <Button
          variant="outline"
          size="sm"
          disabled={pending !== null}
          onClick={() => work.restoring.ask(snapshot.export_id)}
        >
          {uiText("Restore")}
        </Button>
      </div>
    </li>
  );
}

export function PreparedSnapshotsCard({
  snapshots,
  text,
}: {
  snapshots: Snapshots;
  text: SnapshotText;
}) {
  const { overview, prepared } = snapshots.reads;
  const ready = prepared.data?.filter(({ interrupted }) => !interrupted) ?? [];
  const unread = prepared.isError && !overview.isError;
  if (!unread && ready.length === 0) return null;
  return (
    <SettingsCard title={text("prepared.title")} description={text("prepared.detail")}>
      {unread && (
        <ErrorState
          className="my-4"
          title={text("prepared.loadFailed")}
          message={userMessage(prepared.error)}
          onRetry={() => void prepared.refetch()}
          retrying={prepared.isFetching}
        />
      )}
      {!prepared.isError && (
        <ul aria-label={text("prepared.title")} className="settings-list">
          {ready.map((snapshot) => (
            <PreparedRow
              key={snapshot.export_id}
              snapshot={snapshot}
              snapshots={snapshots}
              text={text}
            />
          ))}
        </ul>
      )}
    </SettingsCard>
  );
}
