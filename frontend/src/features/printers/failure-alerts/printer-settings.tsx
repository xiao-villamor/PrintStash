import { useQuery } from "@tanstack/react-query";

import { AlertReachNote } from "@/components/alert-reach";
import {
  PrinterSettingsSection,
  PrinterSettingToggle,
} from "@/components/printer-settings/printer-settings-layout";
import { SettingsSegmented } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import {
  FAILURE_SENSITIVITIES,
  type FailureAlertChoice,
  type PrinterFailureAlerts,
} from "@/lib/api/failure-alerts";
import { useAuth } from "@/lib/auth-context";
import { userMessage } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { printerFailureAlertsOptions, usePrinterFailureAlertCommands } from "./queries";

/** One printer's switch and sensitivity, saved as they change. */
export function PrinterFailureAlertSettings({ printer }: { printer: number }) {
  const { t } = useI18n();
  const query = useQuery(printerFailureAlertsOptions(printer));
  return (
    <PrinterSettingsSection
      compact={false}
      id="failureAlerts"
      label={t("failureAlerts.title")}
      title={t("failureAlerts.title")}
    >
      {query.isPending && (
        <p role="status" className="text-sm text-muted-foreground">
          {t("Loading…")}
        </p>
      )}
      {query.isError && !query.data && (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-3 text-sm">
          {userMessage(query.error)}
          <Button size="sm" variant="outline" onClick={() => void query.refetch()}>
            {t("Retry")}
          </Button>
        </div>
      )}
      {query.data && <Choice printer={printer} alerts={query.data} />}
    </PrinterSettingsSection>
  );
}

function Choice({ printer, alerts }: { printer: number; alerts: PrinterFailureAlerts }) {
  const { t } = useI18n();
  const { user } = useAuth();
  const { save } = usePrinterFailureAlertCommands(printer);
  const saved: FailureAlertChoice = { enabled: alerts.enabled, sensitivity: alerts.sensitivity };
  const { enabled, sensitivity } = save.isPending ? save.variables : saved;
  return (
    <>
      <PrinterSettingToggle
        compact={false}
        title={t("failureAlerts.watch")}
        description={t("failureAlerts.watchHelp")}
        checked={enabled}
        onChange={(next) => save.mutate({ enabled: next, sensitivity })}
        disabled={save.isPending}
      />
      {enabled && (
        <div className="space-y-2 border-t border-border pt-4">
          <p className="text-sm font-medium">{t("failureAlerts.sensitivity")}</p>
          <SettingsSegmented
            label={t("failureAlerts.sensitivity")}
            value={sensitivity}
            options={FAILURE_SENSITIVITIES.map((value) => ({
              value,
              label: t(`failureAlerts.sensitivity.${value}`),
            }))}
            onChange={(next) => save.mutate({ enabled, sensitivity: next })}
            disabled={save.isPending}
          />
          <p className="text-xs text-muted-foreground">{t("failureAlerts.sensitivityHelp")}</p>
        </div>
      )}
      {enabled && alerts.status !== "not_configured" && (
        <AlertReachNote event="print_failure_suspected" printer={printer} />
      )}
      {alerts.status === "not_configured" && (
        <p className="text-sm text-muted-foreground">
          {t(user?.is_superuser ? "failureAlerts.setUpFirst" : "failureAlerts.askAdministrator")}{" "}
          {user?.is_superuser && (
            <Link href="/settings?section=failure-alerts" className="text-primary hover:underline">
              {t("failureAlerts.openSettings")}
            </Link>
          )}
        </p>
      )}
      {save.isError && (
        <p role="alert" className="text-sm text-destructive">
          {userMessage(save.error)}
        </p>
      )}
    </>
  );
}
