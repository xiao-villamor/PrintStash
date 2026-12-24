import { RotateCw } from "lucide-react";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { BackupRunHistory } from "@/components/backup-run-history";
import { BackupDetailsDialog } from "@/components/settings/backup-details-dialog";
import { backupPlace } from "@/components/settings/backup-format";
import { formatBytes, formatDateTime } from "@/components/settings/settings-format";
import type { BackupArchives } from "@/components/settings/use-backup-archives";
import { SettingsCard, SettingsRowMenu, SettingsStatus } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { TabBar } from "@/components/ui/tabs";
import type { BackupMeta, BackupRun } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { userMessage } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { backupSourceKey } from "@/lib/queries/settings-backup-catalog";
import { backupRunsOptions } from "@/lib/queries/settings-backup-runs";

/** What the run that made this backup says about its copies. */
function BackupState({ run }: { run: BackupRun | undefined }) {
  const { t } = useI18n();
  if (!run) return <span className="text-muted-foreground">—</span>;
  const failed = run.destinations.find((destination) => destination.outcome === "failed");
  if (failed)
    return (
      <SettingsStatus tone="warning">
        {t("backup.copyFailed", { name: failed.name })}
      </SettingsStatus>
    );
  if (run.outcome === "running")
    return <SettingsStatus tone="waiting">{t("settings.backupRunRunning")}</SettingsStatus>;
  return run.destinations.every((destination) => destination.verified_at !== null) ? (
    <SettingsStatus tone="success">{uiText("Checked")}</SettingsStatus>
  ) : (
    <SettingsStatus>{uiText("Not checked")}</SettingsStatus>
  );
}

function BackupRow({
  backup,
  run,
  archives,
  onDetails,
}: {
  backup: BackupMeta;
  run: BackupRun | undefined;
  archives: BackupArchives;
  onDetails: () => void;
}) {
  const { t } = useI18n();
  const created = formatDateTime(backup.created_at);
  const busy =
    archives.downloading !== null ||
    archives.restore.busy ||
    archives.creating ||
    archives.deletion.source !== null;
  const locatable = Boolean(backup.source_ref);
  return (
    <div role="row" aria-label={created} className="settings-table-row">
      <span role="cell" className="font-medium">
        {created}
      </span>
      <span role="cell" className="truncate text-muted-foreground" title={backupPlace(backup)}>
        {backupPlace(backup)}
      </span>
      <span role="cell" className="text-muted-foreground">
        {formatBytes(backup.size_bytes)}
      </span>
      <span role="cell" className="text-muted-foreground">
        {backup.app_version}
      </span>
      <span role="cell">
        <BackupState run={run} />
      </span>
      <span role="cell" className="flex items-center justify-end gap-1">
        <Button
          variant="outline"
          size="sm"
          disabled={busy || !locatable}
          title={locatable ? undefined : t("settings.backupSourceUnavailable")}
          onClick={() => archives.restore.ask(backup)}
        >
          {uiText("Restore")}
        </Button>
        <SettingsRowMenu
          label={uiText("More actions for {value1}", { value1: created })}
          items={[
            {
              label: uiText("Download"),
              disabled: busy || !locatable,
              onSelect: () => void archives.download(backup),
            },
            { label: uiText("Details"), onSelect: onDetails },
            {
              label: t("settings.backupDeleteAction"),
              danger: true,
              disabled: busy || !locatable || backup.operations?.physical_delete.allowed === false,
              onSelect: () => archives.deletion.ask(backup),
            },
          ]}
        />
      </span>
    </div>
  );
}

function BackupTable({
  archives,
  runs,
  onDetails,
}: {
  archives: BackupArchives;
  runs: BackupRun[];
  onDetails: (backup: BackupMeta) => void;
}) {
  const { catalog } = archives;
  if (catalog.read.isError)
    return (
      <ErrorState
        layout="inline"
        className="my-4"
        title={uiText("Could not load backup sources.")}
        message={userMessage(catalog.read.error)}
        onRetry={() => void catalog.read.refetch()}
        retrying={catalog.read.isFetching}
      />
    );
  if (catalog.read.isPending)
    return (
      <p role="status" className="py-4 text-sm text-muted-foreground">
        {uiText("Loading…")}
      </p>
    );
  if (catalog.backups.length === 0)
    return archives.unowned.problem ? null : (
      <div className="px-4 py-8 text-center">
        <p className="text-sm font-medium">{uiText("No backups to restore")}</p>
        <p className="text-field text-muted-foreground">
          {uiText("Backups you make or upload appear here.")}
        </p>
      </div>
    );
  return (
    <div
      role="table"
      aria-label={uiText("Your backups")}
      className="settings-table"
      data-table="backups"
    >
      <div role="row" className="settings-table-head">
        <span role="columnheader">{uiText("Created")}</span>
        <span role="columnheader">{uiText("Saved in")}</span>
        <span role="columnheader">{uiText("Size")}</span>
        <span role="columnheader">{uiText("Version")}</span>
        <span role="columnheader">{uiText("State")}</span>
        <span role="columnheader">
          <span className="sr-only">{uiText("Actions")}</span>
        </span>
      </div>
      {catalog.backups.map((backup) => (
        <BackupRow
          key={backupSourceKey(backup)}
          backup={backup}
          run={runs.find((run) => run.backup_id === backup.backup_id)}
          archives={archives}
          onDetails={() => onDetails(backup)}
        />
      ))}
    </div>
  );
}

/** Every backup this Vault can go back to, and what each run did. */
export function BackupListCard({
  archives,
  onRefresh,
}: {
  archives: BackupArchives;
  onRefresh: () => Promise<void>;
}) {
  const { t } = useI18n();
  const { user } = useAuth();
  const runs = useQuery({ ...backupRunsOptions(), enabled: !!user?.is_superuser });
  const [tab, setTab] = useState<"backups" | "runs">("backups");
  const [details, setDetails] = useState<BackupMeta | null>(null);

  async function refresh() {
    if (user?.is_superuser) await Promise.all([onRefresh(), runs.refetch()]);
  }

  return (
    <SettingsCard title={uiText("Your backups")}>
      {details && <BackupDetailsDialog backup={details} onClose={() => setDetails(null)} />}
      <div className="settings-card-tabs">
        <TabBar
          variant="section"
          label={uiText("Your backups")}
          tabs={[
            { key: "backups", label: t("settings.backup") },
            { key: "runs", label: uiText("Run history") },
          ]}
          active={tab}
          onChange={setTab}
        />
        <Button
          variant="ghost"
          size="icon-sm"
          loading={archives.loading}
          aria-label={uiText("Refresh backups")}
          title={uiText("Refresh backups")}
          onClick={() => void refresh()}
        >
          {!archives.loading && <RotateCw className="size-4" aria-hidden />}
        </Button>
      </div>
      {tab === "backups" ? (
        <>
          {archives.unowned.problem && (
            <ErrorState
              layout="inline"
              className="my-4"
              title={uiText("Some backup sources could not be loaded.")}
              message={userMessage(archives.unowned.problem)}
              onRetry={() => archives.unowned.refetch()}
              retrying={archives.unowned.loading}
            />
          )}
          <BackupTable archives={archives} runs={runs.data ?? []} onDetails={setDetails} />
        </>
      ) : (
        <BackupRunHistory onPublished={() => void archives.catalog.read.refetch()} />
      )}
    </SettingsCard>
  );
}
