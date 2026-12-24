import { isMessageKey, type MessageKey } from "@/lib/locale";
import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";
import { useMemo, useState } from "react";
import { AlertTriangle, CheckCircle2, HardDrive } from "lucide-react";

import { AuditSchedulePanel } from "@/components/audit-schedule-panel";

import { backupPlace } from "@/components/settings/backup-format";
import { formatDateTime } from "@/components/settings/settings-format";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { SettingsCard, SettingsEmptyRow } from "@/components/settings-card";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { useQuery } from "@tanstack/react-query";
import {
  auditDetailsOptions,
  auditHistoryOptions,
  isActiveAudit as isActive,
  useMaintenanceCommands,
} from "@/lib/queries/settings-maintenance";
import {
  backupSourcesOptions,
  backupSourceKey as sourceKey,
} from "@/lib/queries/settings-backup-catalog";
import { parseApiError } from "@/lib/errors";
import { toast } from "@/lib/toast";
import { useI18n } from "@/lib/i18n";
import { formatBytes } from "@/lib/format";
import type { BackupMeta } from "@/lib/api";
import type { BackupVerification, VaultAuditFinding } from "@/types";

const AUDIT_PHASE_LABELS = new Map<string, MessageKey>([
  ["database", "maintenance.phaseDatabase"],
  ["ownership_census", "maintenance.phaseStorage"],
  ["references", "maintenance.phaseReferences"],
  ["backups", "maintenance.phaseBackups"],
  ["auto_repair", "maintenance.phaseRepair"],
]);

function storageFileType(identifier: string): string {
  const name = identifier.split(/[\\/]/).at(-1) ?? identifier;
  const separator = name.lastIndexOf(".");
  return separator > -1 && separator < name.length - 1
    ? name.slice(separator + 1).toUpperCase()
    : "stored";
}

function BackupVersionFacts({
  finding,
  className,
}: {
  finding: VaultAuditFinding;
  className: string;
}) {
  const { t } = useI18n();
  const { destination, location, version_id, authorized_at } = finding.details;
  const unrecorded = t("maintenance.backupVersionUnrecorded");
  return (
    <dl className={`grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 ${className}`}>
      <dt className="text-muted-foreground">{t("maintenance.backupVersionArchive")}</dt>
      <dd className="break-all">{finding.resource_identifier}</dd>
      <dt className="text-muted-foreground">{t("maintenance.backupVersionDestination")}</dt>
      <dd className="break-words">{destination ?? unrecorded}</dd>
      <dt className="text-muted-foreground">{t("maintenance.backupVersionLocation")}</dt>
      <dd className="break-all">{location ?? unrecorded}</dd>
      <dt className="text-muted-foreground">{t("maintenance.backupVersionId")}</dt>
      <dd className={version_id ? "break-all font-mono" : undefined}>{version_id || unrecorded}</dd>
      <dt className="text-muted-foreground">{t("maintenance.backupVersionRequested")}</dt>
      <dd>{authorized_at ? formatDateTime(authorized_at) : unrecorded}</dd>
    </dl>
  );
}

export function MaintenancePanel() {
  useUiLocale();
  const { t } = useI18n();
  const commands = useMaintenanceCommands();
  const history = useQuery({ ...auditHistoryOptions(), enabled: !commands.retired });
  const catalog = useQuery({ ...backupSourcesOptions(), enabled: !commands.retired });
  const denied = commands.retired || [401, 403, 404].includes(parseApiError(history.error).status);
  const run = denied ? null : (history.data?.[0] ?? null);
  const findingCount = run ? run.critical_count + run.warning_count + run.info_count : 0;
  const needsDetails =
    run !== null && !isActive(run) && findingCount > 0 && run.findings.length === 0;
  const details = useQuery(auditDetailsOptions(needsDetails ? run.id : null));
  const reportedFindings = needsDetails ? details.data?.findings : run?.findings;
  const busy = commands.busy;
  const checkActive = isActive(run);
  const showFindings = !!reportedFindings?.length;
  const showOutcome =
    !checkActive && (run?.state === "failed" || (run?.state === "completed" && findingCount === 0));
  const backups = catalog.isError ? [] : (catalog.data ?? []);
  const [severity, setSeverity] = useState<"all" | "critical" | "warning" | "info">("all");
  const [verifications, setVerifications] = useState<Record<string, BackupVerification>>({});
  const [verifying, setVerifying] = useState<string | null>(null);
  const [repairTarget, setRepairTarget] = useState<VaultAuditFinding | null>(null);
  const [repairing, setRepairing] = useState(false);

  const deletesBackupCopy = repairTarget?.repair_action === "retry_backup_deletion";

  const phase = run && isActive(run) ? run.current_phase : null;
  const phaseLabel = phase ? AUDIT_PHASE_LABELS.get(phase) : undefined;

  const findings = useMemo(
    () =>
      (reportedFindings ?? []).filter((item) => severity === "all" || item.severity === severity),
    [reportedFindings, severity],
  );
  const unlinkedFindings = useMemo(
    () => (reportedFindings ?? []).filter((item) => item.code === "unowned_blob_detected"),
    [reportedFindings],
  );
  const measuredUnlinkedBytes = useMemo(
    () =>
      unlinkedFindings.reduce((total, finding) => total + (finding.details.actual_size ?? 0), 0),
    [unlinkedFindings],
  );
  const measuredUnlinkedCount = useMemo(
    () => unlinkedFindings.filter((finding) => finding.details.actual_size != null).length,
    [unlinkedFindings],
  );

  async function start(mode: "quick" | "full") {
    try {
      await commands.start(mode);
    } catch (error) {
      if (commands.current()) toast.error(error);
    }
  }
  async function cancel() {
    if (!run) return;
    try {
      await commands.cancel(run.id);
    } catch (error) {
      if (commands.current()) toast.error(error);
    }
  }
  async function act(finding: VaultAuditFinding, action: "repair" | "ignore") {
    try {
      if (action === "repair") await commands.repair(finding.id);
      else await commands.ignore(finding.id);
      if (!commands.current()) return false;
      toast.success(
        action === "repair" ? uiText("Repair completed") : t("settings.auditMarkedReviewed"),
      );
      return true;
    } catch (error) {
      if (commands.current()) toast.error(error);
      return false;
    }
  }
  async function confirmRepair() {
    if (!repairTarget) return;
    setRepairing(true);
    try {
      if (await act(repairTarget, "repair")) setRepairTarget(null);
    } finally {
      if (commands.current()) setRepairing(false);
    }
  }

  async function checkBackup(item: BackupMeta) {
    const sourceRef = sourceKey(item);
    if (!item.source_ref) {
      toast.error(t("settings.backupSourceUnavailable"));
      return;
    }
    setVerifying(sourceRef);
    try {
      const result = await commands.verify(item.backup_id, item.source_ref);
      if (!commands.current()) return;
      setVerifications((current) => ({ ...current, [sourceRef]: result }));
    } catch (error) {
      if (commands.current()) toast.error(error);
    } finally {
      if (commands.current()) setVerifying(null);
    }
  }

  if (commands.retired) return null;
  return (
    <div className="settings-grouped settings-maintenance">
      <section aria-label={t("maintenance.checkNow")}>
        <SettingsCard
          title={t("maintenance.checkNow")}
          description={t("maintenance.checkNowDescription")}
        >
          <div className="settings-list-row">
            <div>
              <h3 className="settings-list-title">{t("auditSchedule.quick")}</h3>
              <p className="settings-list-meta">{t("maintenance.quickDescription")}</p>
            </div>
            <div>
              <Button
                size="sm"
                onClick={() => void start("quick")}
                loading={busy}
                disabled={busy || history.isPending || history.isError || denied || isActive(run)}
              >
                {t("maintenance.runQuick")}
              </Button>
            </div>
          </div>
          <div className="settings-list-row">
            <div>
              <h3 className="settings-list-title">{t("auditSchedule.full")}</h3>
              <p className="settings-list-meta">{t("maintenance.fullDescription")}</p>
            </div>
            <div>
              <Button
                size="sm"
                variant="outline"
                onClick={() => void start("full")}
                loading={busy}
                disabled={busy || history.isPending || history.isError || denied || isActive(run)}
              >
                {t("maintenance.runFull")}
              </Button>
            </div>
          </div>
        </SettingsCard>
      </section>
      <SettingsCard title={uiText("Latest results")}>
        <div className="space-y-4 py-4">
          {history.isError || denied ? (
            <div role="alert" className="flex flex-wrap items-center justify-between gap-3">
              <p>{t("auditSchedule.historyLoadFailed")}</p>
              <Button
                size="sm"
                variant="outline"
                onClick={() => void history.refetch()}
                aria-label={t("maintenance.retryHistory")}
              >
                {t("auditSchedule.retry")}
              </Button>
            </div>
          ) : history.isPending ? (
            <p role="status">{t("auditSchedule.loading")}</p>
          ) : !run ? (
            <p className="text-sm text-muted-foreground">{t("maintenance.noRun")}</p>
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <Badge
                  variant={
                    run.state === "completed"
                      ? findingCount > 0
                        ? "warning"
                        : "success"
                      : run.state === "failed"
                        ? "destructive"
                        : "secondary"
                  }
                >
                  {t(
                    run.state === "completed"
                      ? "auditSchedule.statusCompleted"
                      : run.state === "running"
                        ? "auditSchedule.statusRunning"
                        : run.state === "pending"
                          ? "auditSchedule.statusPending"
                          : run.state === "failed"
                            ? "auditSchedule.statusFailed"
                            : "auditSchedule.statusCancelled",
                  )}
                </Badge>
                <span className="text-muted-foreground">
                  {t(run.mode === "quick" ? "auditSchedule.quick" : "auditSchedule.full")}
                </span>
                {isActive(run) && (
                  <span className="ml-auto text-xs tabular-nums">{Math.round(run.progress)}%</span>
                )}
                {isActive(run) && (
                  <Button size="sm" variant="outline" disabled={busy} onClick={() => void cancel()}>
                    {uiText("Cancel")}
                  </Button>
                )}
              </div>
              {isActive(run) && (
                <p className="text-sm text-muted-foreground" role="status">
                  {t(
                    phaseLabel ??
                      (run.state === "pending"
                        ? "maintenance.checkQueued"
                        : "maintenance.checkRunning"),
                  )}
                </p>
              )}
              {isActive(run) && (
                <div
                  className="h-2 overflow-hidden rounded-full bg-muted"
                  aria-label={uiText("{value1} percent complete", {
                    value1: String(Math.round(run.progress)),
                  })}
                >
                  <div
                    className="h-full origin-left bg-primary transition-transform duration-fast ease-out"
                    style={{ transform: `scaleX(${run.progress / 100})` }}
                  />
                </div>
              )}
              {findingCount > 0 && (
                <p className="text-sm text-muted-foreground">
                  {t("maintenance.findingCount", { count: findingCount })}
                </p>
              )}
              {needsDetails && details.isError ? (
                <div role="alert" className="flex flex-wrap items-center gap-2 text-sm">
                  <p>{t("maintenance.findingsUnavailable")}</p>
                  <Button size="sm" variant="outline" onClick={() => void details.refetch()}>
                    {t("auditSchedule.retry")}
                  </Button>
                </div>
              ) : needsDetails && details.isPending ? (
                <p role="status">{t("auditSchedule.loading")}</p>
              ) : null}
              {showFindings && (
                <div className="flex flex-wrap gap-2">
                  {(
                    [
                      ["all", "maintenance.severityAll", findingCount],
                      ["critical", "maintenance.severityCritical", run.critical_count],
                      ["warning", "maintenance.severityWarning", run.warning_count],
                      ["info", "maintenance.severityInfo", run.info_count],
                    ] as const
                  ).map(([value, label, count]) => (
                    <Button
                      key={value}
                      size="sm"
                      variant={severity === value ? "secondary" : "ghost"}
                      onClick={() => setSeverity(value)}
                    >
                      {t(label, { count })}
                    </Button>
                  ))}
                </div>
              )}
              {unlinkedFindings.length > 0 && (severity === "all" || severity === "info") && (
                <div className="rounded-md border border-border bg-muted/30 p-3">
                  <div className="flex items-start gap-3">
                    <HardDrive className="mt-0.5 h-4 w-4 flex-shrink-0 text-muted-foreground" />
                    <div className="min-w-0 space-y-1">
                      <p className="text-sm font-semibold">{t("settings.auditUnlinkedTitle")}</p>
                      <p className="text-xs font-medium text-foreground">
                        {measuredUnlinkedCount === 0
                          ? t(
                              unlinkedFindings.length === 1
                                ? "settings.auditUnlinkedSummaryUnknownOne"
                                : "settings.auditUnlinkedSummaryUnknownMany",
                              { count: String(unlinkedFindings.length) },
                            )
                          : measuredUnlinkedCount === unlinkedFindings.length
                            ? t(
                                unlinkedFindings.length === 1
                                  ? "settings.auditUnlinkedSummaryOne"
                                  : "settings.auditUnlinkedSummaryMany",
                                {
                                  count: String(unlinkedFindings.length),
                                  size: formatBytes(measuredUnlinkedBytes),
                                },
                              )
                            : t("settings.auditUnlinkedSummaryPartial", {
                                count: String(unlinkedFindings.length),
                                size: formatBytes(measuredUnlinkedBytes),
                              })}
                      </p>
                      <p className="max-w-3xl text-xs text-muted-foreground">
                        {t("settings.auditUnlinkedDescription")}
                      </p>
                    </div>
                  </div>
                </div>
              )}
              {(showFindings || showOutcome) && (
                <div className="space-y-2">
                  {findings.length === 0 ? (
                    <div className="flex items-center gap-2 rounded-md border border-border p-3 text-sm text-muted-foreground">
                      {run.state === "failed" ? (
                        <AlertTriangle className="h-4 w-4 shrink-0 text-warning" />
                      ) : (
                        <CheckCircle2 className="h-4 w-4 shrink-0 text-success" />
                      )}
                      {run.state === "failed"
                        ? t("maintenance.checkIncomplete")
                        : findingCount === 0
                          ? t("maintenance.noProblems")
                          : uiText(" No problems of this kind.")}
                    </div>
                  ) : (
                    findings.map((finding) => {
                      const isUnlinked = finding.code === "unowned_blob_detected";
                      const isStoppedDeletion =
                        finding.code === "backup_deletion_blocked" && !finding.details_unreadable;
                      const findingLabel = `maintenance.finding.${finding.code}`;
                      const fileType = t("settings.auditFileType", {
                        type: storageFileType(finding.resource_identifier),
                      });
                      const size = finding.details.actual_size;
                      const modifiedAt = finding.details.modified_at;
                      const metadata =
                        size != null && modifiedAt
                          ? t("settings.auditFileMetadata", {
                              type: fileType,
                              size: formatBytes(size),
                              modified: formatDateTime(modifiedAt),
                            })
                          : size != null
                            ? t("settings.auditFileMetadataSize", {
                                type: fileType,
                                size: formatBytes(size),
                              })
                            : modifiedAt
                              ? t("settings.auditFileMetadataModified", {
                                  type: fileType,
                                  modified: formatDateTime(modifiedAt),
                                })
                              : t("settings.auditFileMetadataUnavailable", { type: fileType });
                      return (
                        <div
                          key={finding.id}
                          className="flex flex-col gap-3 rounded-md border border-border p-3 sm:flex-row sm:items-center"
                        >
                          <AlertTriangle
                            className={`h-4 w-4 flex-shrink-0 ${finding.severity === "critical" ? "text-destructive" : finding.severity === "warning" ? "text-warning" : "text-muted-foreground"}`}
                          />
                          <div className="min-w-0 flex-1">
                            <p className="text-sm font-medium">
                              {isUnlinked
                                ? t("settings.auditUnlinkedFinding")
                                : isMessageKey(findingLabel)
                                  ? t(findingLabel)
                                  : finding.code}
                            </p>
                            {isStoppedDeletion ? (
                              <BackupVersionFacts finding={finding} className="mt-1 text-xs" />
                            ) : (
                              <p className="truncate text-xs text-muted-foreground">
                                {finding.resource_identifier}
                              </p>
                            )}
                            {isUnlinked && (
                              <p className="text-xs text-muted-foreground">{metadata}</p>
                            )}
                            {finding.details_unreadable && (
                              <p className="text-xs text-warning">
                                {t("settings.auditDetailsUnreadable")}
                              </p>
                            )}
                          </div>
                          {finding.state === "open" ? (
                            <div className="flex gap-2">
                              {finding.repair_action && !finding.details_unreadable && (
                                <Button
                                  size="sm"
                                  disabled={busy || history.isError}
                                  onClick={() => setRepairTarget(finding)}
                                >
                                  {finding.repair_action === "retry_backup_deletion"
                                    ? t("maintenance.deleteBackupVersion")
                                    : uiText(" Repair")}
                                </Button>
                              )}
                              <Button
                                size="sm"
                                variant="ghost"
                                disabled={busy || history.isError}
                                onClick={() => void act(finding, "ignore")}
                              >
                                {t("settings.auditMarkReviewed")}
                              </Button>
                            </div>
                          ) : finding.state === "ignored" ? (
                            <span className="settings-status">{t("settings.auditReviewed")}</span>
                          ) : null}
                        </div>
                      );
                    })
                  )}
                </div>
              )}
            </>
          )}
        </div>
      </SettingsCard>
      <AuditSchedulePanel />

      <SettingsCard
        title={t("maintenance.backupTitle")}
        description={t("maintenance.backupDescription")}
      >
        <div>
          {catalog.isError ? (
            <div role="alert" className="flex flex-wrap items-center justify-between gap-3 py-3">
              <p>{t("maintenance.backupLoadFailed")}</p>
              <Button size="sm" variant="outline" onClick={() => void catalog.refetch()}>
                {t("auditSchedule.retry")}
              </Button>
            </div>
          ) : catalog.isPending ? (
            <p role="status">{t("auditSchedule.loading")}</p>
          ) : backups.length === 0 ? (
            <SettingsEmptyRow>{t("maintenance.noBackups")}</SettingsEmptyRow>
          ) : (
            backups.map((item) => {
              const sourceRef = sourceKey(item);
              const result = verifications[sourceRef];
              return (
                <div key={sourceRef} className="settings-list-row">
                  <div className="min-w-0">
                    <div className="min-w-0">
                      <p className="settings-list-title">{formatDateTime(item.created_at)}</p>
                      <p className="text-xs text-muted-foreground">
                        {formatBytes(item.size_bytes)} ·{" "}
                        {t("maintenance.backupFiles", { count: item.file_count })} ·{" "}
                        {backupPlace(item)}
                      </p>
                      <p className="text-xs text-muted-foreground">
                        {result
                          ? result.valid
                            ? t("{count} files checked, all readable", {
                                count: result.checked_members,
                              })
                            : t("{count} problems found", {
                                count: result.findings.length,
                              })
                          : uiText("Not checked since you opened this page")}
                      </p>
                    </div>
                  </div>
                  <div>
                    {result && (
                      <span
                        className="settings-status"
                        data-tone={result.valid ? undefined : "danger"}
                      >
                        {result.valid ? uiText("Verified") : uiText("Failed")}
                      </span>
                    )}
                    <Button
                      size="sm"
                      variant="outline"
                      loading={verifying === sourceRef}
                      disabled={busy || !item.source_ref}
                      title={!item.source_ref ? t("settings.backupSourceUnavailable") : undefined}
                      onClick={() => void checkBackup(item)}
                    >
                      {uiText(" Check")}
                    </Button>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </SettingsCard>
      <ConfirmModal
        open={repairTarget !== null}
        onClose={() => setRepairTarget(null)}
        onConfirm={() => void confirmRepair()}
        title={
          deletesBackupCopy
            ? t("maintenance.deleteBackupVersionTitle")
            : uiText("Repair this problem?")
        }
        variant={deletesBackupCopy ? "destructive" : "default"}
        description={
          deletesBackupCopy
            ? t("maintenance.retryBackupDeletionDescription")
            : uiText(
                "PrintStash repairs only this problem and records it in the audit log. It never changes your original files.",
              )
        }
        confirmLabel={deletesBackupCopy ? t("maintenance.deleteBackupVersion") : uiText("Repair")}
        busy={repairing}
      >
        {deletesBackupCopy && <BackupVersionFacts finding={repairTarget} className="text-sm" />}
      </ConfirmModal>
    </div>
  );
}
