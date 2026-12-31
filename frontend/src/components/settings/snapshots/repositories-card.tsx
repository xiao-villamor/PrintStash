import { useState } from "react";
import { formatUtcTime } from "@/components/settings/backup-time";
import {
  SnapshotFactsDialog,
  type SnapshotFacts,
} from "@/components/settings/snapshots/facts-dialog";
import { repositoryPlace } from "@/components/settings/snapshots/format";
import { snapshotProblem, type SnapshotText } from "@/components/settings/snapshots/text";
import type { Snapshots } from "@/components/settings/snapshots/use-snapshots";
import { formatDateTime } from "@/components/settings/settings-format";
import {
  SettingsCard,
  SettingsNotice,
  SettingsRowMenu,
  SettingsStatus,
} from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import type { SnapshotOverview, SnapshotRepository } from "@/lib/api/snapshots";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { repositoryIsBusy } from "@/lib/queries/settings-snapshots";

function RepositoryStatus({
  repository,
  text,
}: {
  repository: SnapshotRepository;
  text: SnapshotText;
}) {
  if (repository.state === "pending")
    return <SettingsStatus tone="waiting">{text("state.pending")}</SettingsStatus>;
  if (repositoryIsBusy(repository))
    return <SettingsStatus tone="waiting">{text("state.working")}</SettingsStatus>;
  if (repository.state !== "ready")
    return <SettingsStatus tone="danger">{text(`state.${repository.state}`)}</SettingsStatus>;
  if (repository.problems.length > 0)
    return <SettingsStatus tone="warning">{text("state.attention")}</SettingsStatus>;
  if (repository.latest_outcome === "failed")
    return <SettingsStatus tone="warning">{text("state.lastFailed")}</SettingsStatus>;
  return repository.enabled ? (
    <SettingsStatus tone="success">{text("state.ready")}</SettingsStatus>
  ) : (
    <SettingsStatus>{text("state.readOnly")}</SettingsStatus>
  );
}

function repositoryWarnings(repository: SnapshotRepository, text: SnapshotText): string[] {
  const { error_code, problems, rustic_id, state } = repository;
  const latest = problems.some(({ code }) => code === error_code) ? null : error_code;
  return [
    ...problems.map(({ kind, code, at }) =>
      text(`health.${kind}`, { date: formatDateTime(at), reason: snapshotProblem(text, code) }),
    ),
    ...(latest ? [snapshotProblem(text, latest)] : []),
    ...(state === "locked" ? [text(rustic_id === null ? "locked.unknown" : "locked.hint")] : []),
    ...(repository.same_disk ? [text("sameDisk")] : []),
  ];
}

function MainAction({
  repository,
  snapshots,
  text,
  disabled,
}: {
  repository: SnapshotRepository;
  snapshots: Snapshots;
  text: SnapshotText;
  disabled: boolean;
}) {
  const { work, edits } = snapshots;
  if (repository.state === "locked" && repository.rustic_id !== null)
    return (
      <Button
        variant="outline"
        size="sm"
        disabled={disabled}
        onClick={() => edits.ask({ kind: "unlock", repository, problem: null })}
      >
        {text("action.unlock")}
      </Button>
    );
  if (repository.state !== "ready") return null;
  const replica = repository.primary_id !== null;
  if (!repository.enabled)
    return (
      <Button
        variant="outline"
        size="sm"
        disabled={disabled}
        onClick={() => edits.ask({ kind: "allow", repository })}
      >
        {text(replica ? "action.allowCopies" : "action.allow")}
      </Button>
    );
  if (replica && !repository.problems.some(({ kind }) => kind === "copy")) return null;
  const action = replica ? "retry" : "create";
  return (
    <Button
      variant="outline"
      size="sm"
      disabled={disabled}
      loading={
        work.pending?.kind === "action" &&
        work.pending.repositoryId === repository.id &&
        work.pending.action === action
      }
      onClick={() => void work.start(repository, action)}
    >
      {text(`action.${action}`)}
    </Button>
  );
}

function RepositoryRow({
  repository,
  overview,
  snapshots,
  text,
  onDetails,
}: {
  repository: SnapshotRepository;
  overview: SnapshotOverview;
  snapshots: Snapshots;
  text: SnapshotText;
  onDetails: (facts: SnapshotFacts) => void;
}) {
  const { reads, work, enrollment, edits, working } = snapshots;
  const disabled = !overview.available || working || edits.busy;
  const primary = reads.repositories.find(({ id }) => id === repository.primary_id);
  const place = repositoryPlace(repository, overview.root, reads.connections, text);
  const ready = repository.state === "ready";
  const checked = repository.checked_at ? formatDateTime(repository.checked_at) : uiText("Never");
  const last = repository.last_snapshot_at
    ? formatDateTime(repository.last_snapshot_at)
    : uiText("Never");
  const schedule =
    repository.primary_id !== null
      ? text("schedule.follows", { name: primary?.name ?? text("place.unknown") })
      : repository.automatic
        ? text("schedule.daily", { time: formatUtcTime(repository.time_utc) })
        : text("schedule.manual");
  return (
    <div role="row" aria-label={repository.name} className="settings-table-row">
      <div role="cell">
        <p className="font-medium wrap-anywhere">{repository.name}</p>
        <p className="text-field text-muted-foreground wrap-anywhere">{place}</p>
        {repositoryWarnings(repository, text).map((warning) => (
          <p key={warning} className="mt-1 max-w-prose text-field text-warning">
            {warning}
          </p>
        ))}
      </div>
      <span role="cell">
        <RepositoryStatus repository={repository} text={text} />
      </span>
      <div role="cell" className="text-muted-foreground">
        <p>{schedule}</p>
        <p className="text-field">{text("lastSnapshot", { date: last })}</p>
      </div>
      <span role="cell" className="text-muted-foreground">
        {checked}
      </span>
      <span role="cell" className="flex items-center justify-end gap-1">
        <MainAction repository={repository} snapshots={snapshots} text={text} disabled={disabled} />
        <SettingsRowMenu
          label={uiText("More actions for {value1}", { value1: repository.name })}
          items={[
            ...(ready && repository.enabled && repository.primary_id === null
              ? [
                  {
                    label: text("action.schedule"),
                    disabled,
                    onSelect: () => edits.ask({ kind: "schedule", repository, problem: null }),
                  },
                  {
                    label: text("action.replica"),
                    disabled,
                    onSelect: () => enrollment.open("create", repository),
                  },
                ]
              : []),
            ...(ready && repository.enabled && repository.primary_id !== null
              ? [
                  {
                    label: text("action.retry"),
                    disabled,
                    onSelect: () => void work.start(repository, "retry"),
                  },
                ]
              : []),
            ...(ready
              ? [
                  {
                    label: text("action.check"),
                    disabled,
                    onSelect: () => void work.start(repository, "check"),
                  },
                ]
              : []),
            {
              label: uiText("Details"),
              onSelect: () =>
                onDetails({
                  title: repository.name,
                  facts: [
                    [uiText("Saved in"), place],
                    [
                      text("fact.repositoryId"),
                      repository.rustic_id ?? text("fact.noRepositoryId"),
                    ],
                    [text("column.checked"), checked],
                    [text("column.schedule"), schedule],
                  ],
                }),
            },
            ...(ready && repository.enabled
              ? [
                  {
                    label: text("action.stop"),
                    disabled,
                    onSelect: () =>
                      void edits.save(repository, { enabled: false, automatic: false }),
                  },
                ]
              : []),
            {
              label: text("action.disconnect"),
              danger: true,
              disabled: working || edits.busy,
              onSelect: () => edits.ask({ kind: "disconnect", repository }),
            },
          ]}
        />
      </span>
    </div>
  );
}

function RepositoryTable({
  overview,
  snapshots,
  text,
  onDetails,
}: {
  overview: SnapshotOverview;
  snapshots: Snapshots;
  text: SnapshotText;
  onDetails: (facts: SnapshotFacts) => void;
}) {
  return (
    <div
      role="table"
      aria-label={text("title")}
      className="settings-table"
      data-table="snapshot-repositories"
    >
      <div role="row" className="settings-table-head">
        <span role="columnheader">{text("column.repository")}</span>
        <span role="columnheader">{uiText("State")}</span>
        <span role="columnheader">{text("column.schedule")}</span>
        <span role="columnheader">{text("column.checked")}</span>
        <span role="columnheader">
          <span className="sr-only">{uiText("Actions")}</span>
        </span>
      </div>
      {overview.repositories.map((repository) => (
        <RepositoryRow
          key={repository.id}
          repository={repository}
          overview={overview}
          snapshots={snapshots}
          text={text}
          onDetails={onDetails}
        />
      ))}
    </div>
  );
}

export function SnapshotRepositoriesCard({
  snapshots,
  text,
}: {
  snapshots: Snapshots;
  text: SnapshotText;
}) {
  const [facts, setFacts] = useState<SnapshotFacts | null>(null);
  const { overview, prepared } = snapshots.reads;
  const { enrollment, working } = snapshots;
  const known = overview.isError ? undefined : overview.data;
  return (
    <SettingsCard
      title={text("title")}
      description={text("intro")}
      action={
        known?.available && (
          <>
            <Button
              variant="outline"
              size="sm"
              disabled={working}
              onClick={() => enrollment.open("open")}
            >
              {text("action.open")}
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={working}
              onClick={() => enrollment.open("create")}
            >
              {text("action.new")}
            </Button>
          </>
        )
      }
    >
      {facts && <SnapshotFactsDialog {...facts} onClose={() => setFacts(null)} />}
      {overview.isError && (
        <ErrorState
          className="my-4"
          title={text("loadFailed")}
          message={userMessage(overview.error)}
          onRetry={() => void Promise.all([overview.refetch(), prepared.refetch()])}
          retrying={overview.isFetching}
        />
      )}
      {overview.isPending && (
        <p role="status" className="py-4 text-sm text-muted-foreground">
          {uiText("Loading…")}
        </p>
      )}
      {known && !known.available && (
        <SettingsNotice tone="warning" title={text("unavailable.title")} className="my-4">
          <p>
            {known.reason === null
              ? text("unavailable.detail")
              : snapshotProblem(text, known.reason)}
          </p>
        </SettingsNotice>
      )}
      {known?.available && known.repositories.length === 0 && (
        <div className="px-4 py-8 text-center">
          <p className="text-sm font-medium">{text("empty.title")}</p>
          <p className="text-field text-muted-foreground">{text("empty.detail")}</p>
        </div>
      )}
      {known && known.repositories.length > 0 && (
        <RepositoryTable overview={known} snapshots={snapshots} text={text} onDetails={setFacts} />
      )}
    </SettingsCard>
  );
}
