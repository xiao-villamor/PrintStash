import { SpoolPicker } from "@/components/spool-picker";
import { ErrorState } from "@/components/ui/error-state";
import { uiText } from "@/lib/locale";
import { useSpoolmanStatus, useSpools } from "@/lib/queries";
import { spoolmanErrorMessage } from "@/lib/spoolman-failures";

export interface ChargedSpool {
  id: number;
  selection_target: string;
}

/** The spool that was in a tray nobody chose for the print. */
export function ReceiptSpool({
  value,
  onChange,
  disabled,
}: {
  value: ChargedSpool | null;
  onChange: (spool: ChargedSpool | null) => void;
  disabled: boolean;
}) {
  const settings = useSpoolmanStatus().data;
  const spools = useSpools();
  const inventory = spools.data ?? [];
  return (
    <div className="space-y-2 pb-2 pl-8 pt-1.5">
      <SpoolPicker
        label={uiText("spoolman.review.traySpool")}
        inventory={inventory}
        value={value?.id ?? null}
        clearLabel={uiText("spoolman.review.noSpoolYet")}
        canSelect={(spool) => Boolean(spool.selection_target)}
        disabled={disabled || !settings?.write_enabled || !spools.data}
        onChange={(id) => {
          const target = inventory.find((spool) => spool.id === id)?.selection_target;
          onChange(id !== null && target ? { id, selection_target: target } : null);
        }}
      />
      {settings && !(settings.enabled && settings.write_enabled) && (
        <p role="status" className="text-xs text-muted-foreground">
          {uiText(
            settings.enabled
              ? "spoolman.reason.writeDisabled"
              : "spoolman.reason.integrationDisabled",
          )}
        </p>
      )}
      {spools.isError && (
        <ErrorState
          message={spoolmanErrorMessage(spools.error)}
          retryLabel={uiText("Retry")}
          onRetry={() => void spools.refetch()}
          retrying={spools.isFetching}
        />
      )}
    </div>
  );
}
