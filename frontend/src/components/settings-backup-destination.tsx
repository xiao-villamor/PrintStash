import { Checkbox } from "@/components/ui/checkbox";
import { useI18n } from "@/lib/i18n";

interface BackupChoice {
  checked: boolean;
  onChange: (enabled: boolean) => void;
  ariaLabel: string;
}

export function BackupDestinationRow({
  name,
  description,
  manual,
  automatic,
  disabled,
}: {
  name: string;
  description: string;
  manual: BackupChoice;
  automatic: BackupChoice;
  disabled: boolean;
}) {
  const { t } = useI18n();
  return (
    <div className="grid grid-cols-2 items-center gap-2 py-3 @min-[21rem]/destinations:grid-cols-[minmax(0,1fr)_5.5rem_5.5rem]">
      <div className="min-w-0 wrap-anywhere @max-[21rem]/destinations:col-span-2">
        <p className="text-sm font-medium text-foreground">{name}</p>
        <p className="text-xs text-muted-foreground">{description}</p>
      </div>
      {(
        [
          ["settings.backupManualColumn", manual],
          ["settings.backupAutomaticColumn", automatic],
        ] as const
      ).map(([label, choice]) => (
        <label
          key={label}
          className="flex flex-wrap items-center justify-center gap-2 text-xs @max-[21rem]/destinations:min-h-11"
        >
          <Checkbox {...choice} disabled={disabled} />
          <span aria-hidden className="@min-[21rem]/destinations:hidden">
            {t(label)}
          </span>
        </label>
      ))}
    </div>
  );
}
