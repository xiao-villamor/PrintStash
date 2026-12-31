import { useId } from "react";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { useI18n } from "@/lib/i18n";
import type { EnergyHealth } from "@/lib/api/energy";
import { diagnostic, energyError } from "./presentation";

const HEALTH_DOT = {
  connected: "bg-success",
  checking: "bg-muted-foreground",
  draft: "bg-muted-foreground",
  paused: "bg-muted-foreground",
  retired: "bg-muted-foreground",
  delayed: "bg-warning",
  no_data: "bg-warning",
  review: "bg-warning",
  unauthorized: "bg-destructive",
} as const satisfies Record<EnergyHealth, string>;

/** A state beside a title is a dot and a word, like the printer's Machine section. */
export function EnergyStatus({ health }: { health: EnergyHealth }) {
  const { t } = useI18n();
  return (
    <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
      <span aria-hidden className={`size-1.5 shrink-0 rounded-full ${HEALTH_DOT[health]}`} />
      {t(`energy.health.${health}`)}
    </span>
  );
}

export function EnergyDiagnostic({ code }: { code: string | null }) {
  const { t } = useI18n();
  const key = diagnostic(code);
  return key && <p className="text-sm text-muted-foreground">{t(key)}</p>;
}

export function EnergyError({ error, retry }: { error: Error; retry?: () => void }) {
  const { t } = useI18n();
  return (
    <div role="alert" className="flex flex-wrap items-center gap-2 text-sm text-destructive">
      <span>{t(energyError(error))}</span>
      {retry && (
        <Button size="sm" variant="outline" type="button" onClick={retry}>
          {t("Retry")}
        </Button>
      )}
    </div>
  );
}

export function EnergySelect({
  label,
  children,
  ...props
}: React.ComponentProps<"select"> & { label: string }) {
  const id = useId();
  return (
    <FormField label={label} htmlFor={id}>
      <select {...props} id={id} className="dropdown-field h-9 w-full min-w-0 px-3 text-sm">
        {children}
      </select>
    </FormField>
  );
}
