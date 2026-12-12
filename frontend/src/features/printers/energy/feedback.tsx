import { useId } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { useI18n } from "@/lib/i18n";
import type { EnergyHealth } from "@/lib/api/energy";
import { diagnostic, energyError } from "./presentation";

export function EnergyStatus({ health }: { health: EnergyHealth }) {
  const { t } = useI18n();
  return (
    <Badge variant={health === "connected" ? "success" : "secondary"}>
      {t(`energy.health.${health}`)}
    </Badge>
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
