import { snapshotLabel } from "@/components/settings/snapshots/format";
import { RefreshCw } from "lucide-react";
import { useState } from "react";
import { SnapshotRetention } from "@/components/settings/snapshot-retention";
import {
  SnapshotFactsDialog,
  type SnapshotFacts,
} from "@/components/settings/snapshots/facts-dialog";
import type { SnapshotText } from "@/components/settings/snapshots/text";
import type { Snapshots } from "@/components/settings/snapshots/use-snapshots";
import { formatBytes, formatDateTime } from "@/components/settings/settings-format";
import {
  SettingsCard,
  SettingsNotice,
  SettingsRowMenu,
  SettingsStatus,
} from "@/components/settings-card";
import { SETTINGS_FIELD } from "@/components/settings-controls";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import type { SnapshotEntry, SnapshotRepository } from "@/lib/api/snapshots";
import { userMessage } from "@/lib/errors";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { SNAPSHOT_PAGE_SIZE } from "@/lib/queries/settings-snapshots";
import { cn } from "@/lib/utils";

function SnapshotRow({
  entry,
  repository,
  snapshots,
  text,
  onDetails,
}: {
  entry: SnapshotEntry;
  repository: SnapshotRepository;
  snapshots: Snapshots;
  text: SnapshotText;
  onDetails: (facts: SnapshotFacts) => void;
}) {
  const { work } = snapshots;
  const created = snapshotLabel(entry);
  const disabled =
    snapshots.working || repository.state !== "ready" || !snapshots.reads.overview.data?.available;
  const preparing =
    work.pending?.kind === "action" &&
    work.pending.action === "export" &&
    work.pending.snapshotId === entry.snapshot_id;
  return (
    <div role="row" aria-label={created} className="settings-table-row">
      <span role="cell" className="font-medium">
        {formatDateTime(entry.created_at)}
        <span className="block font-mono text-xs font-normal text-muted-foreground">
          {entry.snapshot_id.slice(0, 10)}
        </span>
      </span>
      <span role="cell">
        {entry.failed_check_at ? (
          <SettingsStatus tone="danger">
            {text("entry.failedCheck", { date: formatDateTime(entry.failed_check_at) })}
          </SettingsStatus>
        ) : entry.verified_at ? (
          <SettingsStatus tone="success">
            {text("entry.checked", { date: formatDateTime(entry.verified_at) })}
          </SettingsStatus>
        ) : (
          <SettingsStatus>{uiText("Not checked")}</SettingsStatus>
        )}
      </span>
      <span role="cell" className="text-muted-foreground">
        {formatBytes(entry.size_bytes)}
      </span>
      <span role="cell" className="text-muted-foreground">
        {text("entry.added", { size: formatBytes(entry.added_bytes) })}
      </span>
      <span role="cell" className="flex items-center justify-end gap-1">
        <Button
          variant="outline"
          size="sm"
          disabled={disabled}
          loading={preparing}
          onClick={() => void work.prepare(repository, entry, "restore")}
        >
          {text("action.prepare")}
        </Button>
        <SettingsRowMenu
          label={uiText("More actions for {value1}", { value1: created })}
          items={[
            {
              label: uiText("Download"),
              disabled,
              onSelect: () => void work.prepare(repository, entry, "download"),
            },
            {
              label: text("action.verify"),
              disabled,
              onSelect: () => void work.start(repository, "verify", entry),
            },
            {
              label: uiText("Details"),
              onSelect: () =>
                onDetails({
                  title: created,
                  facts: [
                    [text("fact.snapshotId"), entry.snapshot_id],
                    [uiText("Backup ID"), entry.backup_id],
                    ...(entry.original === null
                      ? []
                      : [[text("fact.original"), entry.original] as const]),
                  ],
                }),
            },
          ]}
        />
      </span>
    </div>
  );
}

function SnapshotPager({ snapshots, total }: { snapshots: Snapshots; total: number }) {
  const { offset, setOffset, entries } = snapshots.reads;
  if (offset === 0 && total <= SNAPSHOT_PAGE_SIZE) return null;
  return (
    <div className="flex flex-wrap items-center justify-end gap-2 py-3">
      <Button
        size="xs"
        variant="outline"
        disabled={offset === 0 || entries.isPlaceholderData}
        onClick={() => setOffset(offset - SNAPSHOT_PAGE_SIZE)}
      >
        {uiText("Previous page")}
      </Button>
      <span className="text-xs text-muted-foreground" aria-live="polite">
        {uiText("Page {page}", { page: formatNumber(offset / SNAPSHOT_PAGE_SIZE + 1) })}
      </span>
      <Button
        size="xs"
        variant="outline"
        disabled={offset + SNAPSHOT_PAGE_SIZE >= total || entries.isPlaceholderData}
        onClick={() => setOffset(offset + SNAPSHOT_PAGE_SIZE)}
      >
        {uiText("Next page")}
      </Button>
    </div>
  );
}

function SnapshotTable({
  repository,
  snapshots,
  text,
  onDetails,
}: {
  repository: SnapshotRepository;
  snapshots: Snapshots;
  text: SnapshotText;
  onDetails: (facts: SnapshotFacts) => void;
}) {
  const { entries } = snapshots.reads;
  if (entries.isError)
    return (
      <ErrorState
        className="my-4"
        title={text("entries.loadFailed")}
        message={userMessage(entries.error)}
        onRetry={() => void entries.refetch()}
        retrying={entries.isFetching}
      />
    );
  if (entries.isPending)
    return (
      <p role="status" className="py-4 text-sm text-muted-foreground">
        {uiText("Loading…")}
      </p>
    );
  if (entries.data.total === 0)
    return (
      <div className="px-4 py-8 text-center">
        <p className="text-sm font-medium">{text("entries.empty")}</p>
        <p className="text-field text-muted-foreground">{text("entries.emptyDetail")}</p>
      </div>
    );
  return (
    <>
      <div
        role="table"
        aria-label={text("entries.title")}
        className="settings-table"
        data-table="snapshots"
      >
        <div role="row" className="settings-table-head">
          <span role="columnheader">{uiText("Created")}</span>
          <span role="columnheader">{uiText("State")}</span>
          <span role="columnheader">{text("column.size")}</span>
          <span role="columnheader">{text("column.added")}</span>
          <span role="columnheader">
            <span className="sr-only">{uiText("Actions")}</span>
          </span>
        </div>
        {entries.data.items.map((entry) => (
          <SnapshotRow
            key={entry.snapshot_id}
            entry={entry}
            repository={repository}
            snapshots={snapshots}
            text={text}
            onDetails={onDetails}
          />
        ))}
      </div>
      <SnapshotPager snapshots={snapshots} total={entries.data.total} />
    </>
  );
}

function PreparingNotice({ snapshots, text }: { snapshots: Snapshots; text: SnapshotText }) {
  const { pending } = snapshots.work;
  if (pending?.kind !== "action" || pending.action !== "export") return null;
  return (
    <SettingsNotice tone="info" role="status" title={text("preparing.title")} className="my-4">
      <p>{text("preparing.detail")}</p>
    </SettingsNotice>
  );
}

export function SnapshotEntriesCard({
  repository,
  snapshots,
  text,
}: {
  repository: SnapshotRepository;
  snapshots: Snapshots;
  text: SnapshotText;
}) {
  const [facts, setFacts] = useState<SnapshotFacts | null>(null);
  const { reads, work, working } = snapshots;
  const overview = reads.overview.data;
  return (
    <SettingsCard
      title={text("entries.title")}
      description={text("entries.kept")}
      action={
        <>
          {reads.repositories.length > 1 && (
            <select
              aria-label={text("column.repository")}
              value={repository.id}
              onChange={(event) => reads.select(event.target.value)}
              className={cn(SETTINGS_FIELD, "w-auto max-w-60")}
            >
              {reads.repositories.map(({ id, name }) => (
                <option key={id} value={id}>
                  {name}
                </option>
              ))}
            </select>
          )}
          <Button
            variant="outline"
            size="sm"
            disabled={working || !overview?.available || repository.rustic_id === null}
            loading={work.pending?.kind === "action" && work.pending.action === "refresh"}
            onClick={() => void work.start(repository, "refresh")}
          >
            <RefreshCw className="size-4" aria-hidden />
            {text("action.refresh")}
          </Button>
        </>
      }
    >
      {facts && <SnapshotFactsDialog {...facts} onClose={() => setFacts(null)} />}
      <PreparingNotice snapshots={snapshots} text={text} />
      <SnapshotTable
        repository={repository}
        snapshots={snapshots}
        text={text}
        onDetails={setFacts}
      />
      {overview?.retention_enabled && repository.state === "ready" && repository.enabled && (
        <SnapshotRetention key={repository.id} repository={repository} />
      )}
    </SettingsCard>
  );
}
