import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Modal } from "@/components/ui/modal";
import { deleteEnergyBinding, type BindingRead } from "@/lib/api/energy";
import { useAuth } from "@/lib/auth-context";
import { cn } from "@/lib/utils";
import { parseApiError } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { queryKeys } from "@/lib/query-client";
import { getSessionVersion } from "@/lib/session-transport";
import { EnergyAlerts } from "./alerts";
import { EnergyTariffs } from "./tariffs";
import { BindingEditor } from "./binding-editor";
import { EnergyDiagnostic, EnergyError, EnergySelect, EnergyStatus } from "./feedback";
import { MeterHistory } from "./meter-history";
import { energyDate } from "./presentation";
import { energyBindingOptions, energyKeys, energyMeterOptions } from "./queries";

export function PrinterEnergyPanel({
  printerId,
  canView,
}: {
  printerId: number;
  canView: boolean;
}) {
  const { user } = useAuth();
  const scope = `${user?.id}:${getSessionVersion()}`;
  if (!user || !canView) return null;
  return (
    <PrinterEnergy
      key={`${scope}:${printerId}`}
      scope={scope}
      printer={printerId}
      admin={user.is_superuser}
    />
  );
}

function PrinterEnergy({
  scope,
  printer,
  admin,
}: {
  scope: string;
  printer: number;
  admin: boolean;
}) {
  const { t, locale } = useI18n();
  const [hours, setHours] = useState(24);
  const meter = useQuery(energyMeterOptions(scope, printer, hours));
  const forbidden = meter.isError && [401, 403, 404].includes(parseApiError(meter.error).status);
  const result = meter.isSuccess ? meter.data : null;
  const last = energyDate(result?.last_success ?? null, locale);
  const due = energyDate(result?.next_due ?? null, locale);

  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <CardTitle>{t("energy.title")}</CardTitle>
          {result?.health && <EnergyStatus health={result.health} />}
        </div>
        <EnergySelect
          label={t("energy.window")}
          value={hours}
          onChange={(event) => setHours(Number(event.target.value))}
        >
          <option value={1}>{t("energy.oneHour")}</option>
          <option value={24}>{t("energy.oneDay")}</option>
          <option value={168}>{t("energy.oneWeek")}</option>
        </EnergySelect>
      </CardHeader>
      <CardContent className="space-y-3">
        {meter.isPending && (
          <p role="status" className="text-sm text-muted-foreground">
            {t("energy.loading")}
          </p>
        )}
        {meter.isError && <EnergyError error={meter.error} retry={() => void meter.refetch()} />}
        {result && (
          <>
            {(last || due) && (
              <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
                {last && <span>{t("energy.lastReading", { date: last })}</span>}
                {due && <span>{t("energy.nextReading", { date: due })}</span>}
              </div>
            )}
            <EnergyDiagnostic code={result.error_code} />
            <MeterHistory
              points={result.points}
              truncated={result.truncated}
              hours={hours}
              end={meter.dataUpdatedAt}
            />
          </>
        )}
        {admin && !forbidden && <BindingControls scope={scope} printer={printer} />}
        {admin && !forbidden && <EnergyTariffs printerId={printer} />}
        {admin && !forbidden && <EnergyAlerts printerId={printer} />}
      </CardContent>
    </Card>
  );
}

/**
 * The outlet assignment on its own, for the printer's quick connection editor.
 * Assignments are superuser-only on the server, so other users see nothing.
 */
export function PrinterOutletSettings({ printerId }: { printerId: number }) {
  const { t } = useI18n();
  const { user } = useAuth();
  if (!user?.is_superuser) return null;
  const scope = `${user.id}:${getSessionVersion()}`;
  return (
    <section
      aria-labelledby={`printer-${printerId}-outlet`}
      className="mt-4 space-y-3 border-t border-border pt-4"
    >
      <h2 id={`printer-${printerId}-outlet`} className="text-sm font-semibold">
        {t("energy.outletSection")}
      </h2>
      <BindingControls key={scope} scope={scope} printer={printerId} className="" />
    </section>
  );
}

function BindingControls({
  scope,
  printer,
  className = "border-t border-border pt-3",
}: {
  scope: string;
  printer: number;
  className?: string;
}) {
  const { t } = useI18n();
  const client = useQueryClient();
  const binding = useQuery(energyBindingOptions(scope, printer));
  const [editor, setEditor] = useState<
    { kind: "assign"; base: BindingRead | null } | { kind: "remove"; base: BindingRead } | null
  >(null);
  const remove = useMutation({
    mutationFn: (id: number) => deleteEnergyBinding(printer, id),
    onSettled: () => {
      void Promise.all([
        client.invalidateQueries({ queryKey: energyKeys.binding(scope, printer) }),
        client.invalidateQueries({ queryKey: energyKeys.meter(scope, printer) }),
        client.invalidateQueries({ queryKey: queryKeys.fleetSummary }),
      ]);
    },
  });
  const current = binding.isSuccess ? binding.data : null;
  // A fresh read may invalidate the edit base while the dialog is open.
  const changed = editor !== null && editor.base?.id !== current?.id;
  return (
    <div className={cn("space-y-3", className)}>
      {binding.isPending && (
        <p role="status" className="text-sm text-muted-foreground">
          {t("energy.loading")}
        </p>
      )}
      {binding.isError && (
        <EnergyError error={binding.error} retry={() => void binding.refetch()} />
      )}
      {binding.isSuccess && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="min-w-0 space-y-0.5">
              <p className="break-all text-sm font-medium">
                {current?.physical_id ?? t("energy.noBinding")}
              </p>
              {current && (
                <p className="break-all text-xs text-muted-foreground">
                  {[current.energy_entity, current.power_entity].filter(Boolean).join(" · ")}
                  {" · "}
                  {t(
                    current.derived || !current.energy_entity
                      ? "energy.estimatedSource"
                      : "energy.measuredSource",
                  )}
                </p>
              )}
              <Link
                to="/settings"
                search={{ section: "energy" }}
                hash="energy"
                className="text-xs text-muted-foreground underline underline-offset-2"
              >
                {t("energy.manageConnections")}
              </Link>
            </div>
            <div className="flex flex-wrap gap-2">
              {current && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    remove.reset();
                    setEditor({ kind: "remove", base: current });
                  }}
                >
                  {t("energy.unlink")}
                </Button>
              )}
              <Button
                variant="outline"
                size="sm"
                onClick={() => setEditor({ kind: "assign", base: current })}
              >
                {t(current ? "energy.replaceBinding" : "energy.assign")}
              </Button>
            </div>
          </div>
          {changed && (
            <Modal
              open
              onClose={() => setEditor(null)}
              title={t("energy.bindingChanged")}
              description={t("energy.conflict")}
            />
          )}
          {!changed && editor?.kind === "assign" && (
            <BindingEditor
              scope={scope}
              printer={printer}
              initial={editor.base}
              close={() => setEditor(null)}
            />
          )}
          {!changed && editor?.kind === "remove" && (
            <Modal
              open
              onClose={() => setEditor(null)}
              dismissible={!remove.isPending}
              title={t("energy.unlink")}
              description={t("energy.unlinkHint")}
              footer={
                <Button
                  variant="destructive"
                  disabled={remove.isPending || remove.isError}
                  onClick={() =>
                    remove.mutate(editor.base.id, { onSuccess: () => setEditor(null) })
                  }
                >
                  {t("energy.unlink")}
                </Button>
              }
            >
              <p className="text-sm font-medium break-all">{editor.base.physical_id}</p>
              {remove.isError && <EnergyError error={remove.error} />}
            </Modal>
          )}
        </>
      )}
    </div>
  );
}
