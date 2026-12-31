import { useId } from "react";
import {
  localTimeZoneName,
  localToUtcTime,
  utcToLocalTime,
} from "@/components/settings/backup-time";
import type { BackupDestinations } from "@/components/settings/use-backup-destinations";
import { SettingsCard, SettingsSwitch } from "@/components/settings-card";
import { Input } from "@/components/ui/input";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

/** When the daily backup runs and how long this machine keeps its copies. */
export function BackupScheduleCard({ destinations }: { destinations: BackupDestinations }) {
  const { t } = useI18n();
  const id = useId();
  const { policy, disabled, timeDisabled } = destinations;
  const enabled = policy.values?.automatic_backups_enabled ?? false;
  const utcTime = policy.values?.automatic_backup_time_utc ?? "";
  const { retention } = policy;
  return (
    <SettingsCard title={uiText("Daily backups")}>
      <div className="settings-preference-row">
        <span>{uiText("Back up every day")}</span>
        <SettingsSwitch
          checked={enabled}
          onChange={(value) => policy.edit("automatic_backups_enabled", value)}
          label={uiText("Back up every day")}
          disabled={disabled}
        />
      </div>
      <div className={cn("settings-list-row", !enabled && "text-muted-foreground")}>
        <div>
          <label htmlFor={`${id}-time`} className="text-sm font-medium">
            {uiText("Time")}
          </label>
          <p id={`${id}-time-hint`} className="text-field text-muted-foreground">
            {utcTime
              ? t("backup.localTime", { place: localTimeZoneName(), time: utcTime })
              : uiText("Enter a time.")}
          </p>
        </div>
        <div>
          <Input
            id={`${id}-time`}
            type="time"
            value={utcToLocalTime(utcTime)}
            aria-describedby={`${id}-time-hint`}
            aria-invalid={(policy.values !== null && !utcTime) || undefined}
            onChange={(event) =>
              policy.edit("automatic_backup_time_utc", localToUtcTime(event.target.value))
            }
            disabled={timeDisabled || !enabled}
            className="w-32.5 font-mono"
          />
        </div>
      </div>
      <div className="settings-list-row">
        <div>
          <label htmlFor={`${id}-retention`} className="text-sm font-medium">
            {uiText("Keep local backups for")}
          </label>
          <p id={`${id}-retention-hint`} className="text-field text-muted-foreground">
            {uiText("From 0 to 365 days. 0 keeps them forever. Remote copies are not deleted.")}
          </p>
          {retention.invalid && (
            <p id={`${id}-retention-error`} role="alert" className="text-field text-destructive">
              {t("settings.backupRetentionError")}
            </p>
          )}
        </div>
        <div>
          <Input
            id={`${id}-retention`}
            type="number"
            min={0}
            max={365}
            value={retention.text}
            disabled={timeDisabled}
            aria-invalid={retention.invalid || undefined}
            aria-describedby={
              retention.invalid
                ? `${id}-retention-hint ${id}-retention-error`
                : `${id}-retention-hint`
            }
            onChange={(event) => retention.edit(event.target.value)}
            className="w-21 font-mono"
          />
          <span className="text-sm text-muted-foreground">{uiText("days")}</span>
        </div>
      </div>
    </SettingsCard>
  );
}
