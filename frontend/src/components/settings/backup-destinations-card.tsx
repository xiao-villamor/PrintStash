import { Plus } from "lucide-react";
import type { BackupDestinations } from "@/components/settings/use-backup-destinations";
import { SettingsCard } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

interface Choice {
  checked: boolean;
  onChange: (enabled: boolean) => void;
  ariaLabel: string;
}

function DestinationRow({
  name,
  detail,
  manual,
  daily,
  disabled,
}: {
  name: string;
  detail: string;
  manual: Choice;
  daily: Choice;
  disabled: boolean;
}) {
  return (
    <div role="row" aria-label={name} className="settings-table-row">
      <div role="cell">
        <p className="font-medium wrap-anywhere">{name}</p>
        <p className="text-field text-muted-foreground">{detail}</p>
      </div>
      {(
        [
          [uiText("Manual"), manual],
          [uiText("Daily"), daily],
        ] as const
      ).map(([label, choice]) => (
        <span key={label} role="cell">
          <label className="flex items-center justify-center gap-2 @max-[48rem]:justify-start">
            <Checkbox {...choice} disabled={disabled} />
            <span aria-hidden className="text-field text-muted-foreground @min-[48rem]:hidden">
              {label}
            </span>
          </label>
        </span>
      ))}
    </div>
  );
}

/** Which places receive the backups a person starts and the daily ones. */
export function BackupDestinationsCard({
  destinations,
  onAddStorage,
}: {
  destinations: BackupDestinations;
  onAddStorage: () => void;
}) {
  const { t } = useI18n();
  const { policy, connections, disabled } = destinations;
  return (
    <SettingsCard
      title={uiText("Where backups go")}
      action={
        <Button variant="outline" size="sm" onClick={onAddStorage}>
          <Plus className="size-4" aria-hidden />
          {uiText("Add remote storage")}
        </Button>
      }
    >
      <div
        role="table"
        aria-label={uiText("Where backups go")}
        className="settings-table"
        data-table="backup-destinations"
      >
        <div role="row" className="settings-table-head">
          <span role="columnheader">{uiText("Destination")}</span>
          <span role="columnheader" className="text-center">
            {uiText("Manual")}
          </span>
          <span role="columnheader" className="text-center">
            {uiText("Daily")}
          </span>
        </div>
        <DestinationRow
          name={uiText("This machine")}
          detail={uiText("In the PrintStash data folder")}
          disabled={disabled}
          manual={{
            checked: policy.values?.manual_local_backup_enabled ?? true,
            onChange: (value) => policy.edit("manual_local_backup_enabled", value),
            ariaLabel: t("settings.backupLocalManual"),
          }}
          daily={{
            checked: policy.values?.automatic_local_backup_enabled ?? true,
            onChange: (value) => policy.edit("automatic_local_backup_enabled", value),
            ariaLabel: t("settings.backupLocalAutomatic"),
          }}
        />
        {connections.map((connection) => (
          <DestinationRow
            key={connection.id}
            name={connection.name}
            detail={
              connection.enabled
                ? connection.kind
                : `${connection.kind} · ${t("settings.backupDestinationPaused")}`
            }
            disabled={disabled}
            manual={{
              checked: connection.manual_backup_enabled,
              onChange: (value) =>
                destinations.select(connection.id, "manual_backup_enabled", value),
              ariaLabel: t("settings.backupUseManual", { name: connection.name }),
            }}
            daily={{
              checked: connection.automatic_backup_enabled,
              onChange: (value) =>
                destinations.select(connection.id, "automatic_backup_enabled", value),
              ariaLabel: t("settings.backupUseAutomatic", { name: connection.name }),
            }}
          />
        ))}
      </div>
    </SettingsCard>
  );
}
