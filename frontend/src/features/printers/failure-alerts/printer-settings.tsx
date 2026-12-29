import { useId } from "react";
import { useQuery } from "@tanstack/react-query";

import { AlertReachNote } from "@/components/alert-reach";
import { SettingsSegmented } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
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
    <section
      aria-label={t("failureAlerts.title")}
      className="space-y-4 rounded-md border border-border bg-card p-4"
    >
      <h2 className="font-semibold">{t("failureAlerts.title")}</h2>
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
    </section>
  );
}

function Choice({ printer, alerts }: { printer: number; alerts: PrinterFailureAlerts }) {
  const { t } = useI18n();
  const { user } = useAuth();
  const helpId = useId();
  const { save } = usePrinterFailureAlertCommands(printer);
  const saved: FailureAlertChoice = { enabled: alerts.enabled, sensitivity: alerts.sensitivity };
  const { enabled, sensitivity } = save.isPending ? save.variables : saved;
  return (
    <>
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0 text-sm">
          <p className="font-medium">{t("failureAlerts.watch")}</p>
          <p id={helpId} className="mt-0.5 text-muted-foreground">
            {t("failureAlerts.watchHelp")}
          </p>
        </div>
        <Switch
          checked={enabled}
          onChange={(next) => save.mutate({ enabled: next, sensitivity })}
          label={t("failureAlerts.watch")}
          descriptionId={helpId}
          disabled={save.isPending}
          stateLabels={{ on: t("On"), off: t("Off") }}
        />
      </div>
      {enabled && (
        <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
          <div className="min-w-0 text-sm">
            <p className="font-medium">{t("failureAlerts.sensitivity")}</p>
            <p className="mt-0.5 text-muted-foreground">{t("failureAlerts.sensitivityHelp")}</p>
          </div>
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
