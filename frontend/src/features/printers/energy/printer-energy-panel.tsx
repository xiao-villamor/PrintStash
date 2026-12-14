import { useId, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { deleteEnergyBinding, type BindingRead } from "@/lib/api/energy";
import { useAuth } from "@/lib/auth-context";
import { parseApiError } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { queryKeys } from "@/lib/query-client";
import { getSessionVersion } from "@/lib/session-transport";
import { RangeSegments } from "@/components/ui/range-segments";
import { EnergyAlerts } from "./alerts";
import { EnergyTariffs } from "./tariffs";
import { BindingEditor } from "./binding-editor";
import { EnergyDiagnostic, EnergyError, EnergyStatus } from "./feedback";
import { MeterHistory } from "./meter-history";
import { energyDate } from "./presentation";
import { energyBindingOptions, energyKeys, energyMeterOptions } from "./queries";

// Hours of history, labelled like the temperature history's windows.
const RANGES = (
  [
    ["1", "1h"],
    ["24", "24h"],
    ["168", "7d"],
  ] as const
).map(([value, label]) => ({ value, label }));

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
  const headingId = useId();
  const [hours, setHours] = useState(24);
  const meter = useQuery(energyMeterOptions(scope, printer, hours));
  const forbidden = meter.isError && [401, 403, 404].includes(parseApiError(meter.error).status);
  const result = meter.isSuccess ? meter.data : null;
  const last = energyDate(result?.last_success ?? null, locale);
  const due = energyDate(result?.next_due ?? null, locale);

  // Two columns of the printer workbench: what the outlet measured, and how
  // it is set up. The Telemetry tab's grid places them.
  return (
    <>
      <div className="printer-workbench-column">
        <section className="printer-desk-section" aria-labelledby={headingId}>
          <div className="printer-desk-heading">
            <h2 id={headingId}>{t("energy.title")}</h2>
            <div className="flex flex-wrap items-center gap-4">
              {result?.health && <EnergyStatus health={result.health} />}
              <RangeSegments
                label={t("Range")}
                value={String(hours)}
                options={RANGES}
                onChange={(value) => setHours(Number(value))}
              />
            </div>
          </div>
          {meter.isPending && (
            <p role="status" className="text-sm text-muted-foreground">
              {t("energy.loading")}
            </p>
          )}
          {meter.isError && <EnergyError error={meter.error} retry={() => void meter.refetch()} />}
          {result && (
            <>
              <EnergyDiagnostic code={result.error_code} />
              <MeterHistory
                points={result.points}
                truncated={result.truncated}
                hours={hours}
                end={meter.dataUpdatedAt}
              />
              {(last || due) && (
                <p className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
                  {last && <span>{t("energy.lastReading", { date: last })}</span>}
                  {due && <span>{t("energy.nextReading", { date: due })}</span>}
                </p>
              )}
            </>
          )}
        </section>
      </div>
      {admin && !forbidden && (
        <aside className="printer-workbench-column" aria-label={t("energy.setup")}>
          <BindingControls scope={scope} printer={printer} />
          <EnergyTariffs printerId={printer} />
          <EnergyAlerts printerId={printer} />
        </aside>
      )}
    </>
  );
}

function BindingControls({ scope, printer }: { scope: string; printer: number }) {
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
  const headingId = useId();
  const source =
    current &&
    t(
      current.derived || !current.energy_entity
        ? "energy.estimatedSource"
        : "energy.measuredSource",
    );
  const entities = current
    ? [...new Set([current.energy_entity, current.power_entity].filter(Boolean))]
    : [];
  return (
    <section className="printer-desk-section" aria-labelledby={headingId}>
      <div className="printer-desk-heading">
        <h2 id={headingId}>{t("energy.outlet")}</h2>
        {binding.isSuccess && (
          <Button
            variant="outline"
            size="xs"
            onClick={() => setEditor({ kind: "assign", base: current })}
          >
            {t(current ? "energy.replaceBinding" : "energy.assign")}
          </Button>
        )}
      </div>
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
          {current ? (
            <div className="min-w-0 space-y-1">
              <p className="break-all text-sm font-medium">{current.physical_id}</p>
              <p className="text-sm text-muted-foreground">{source}</p>
              {entities.length > 0 && (
                <p className="break-all font-mono text-2xs text-muted-foreground">
                  {entities.join(" · ")}
                </p>
              )}
            </div>
          ) : (
            <p className="text-sm text-muted-foreground">{t("energy.noBinding")}</p>
          )}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Link
              to="/settings"
              search={{ section: "energy" }}
              hash="energy"
              className="inline-flex items-center gap-1 text-sm text-muted-foreground transition-colors duration-press hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {t("energy.manageConnections")}
              <ChevronRight aria-hidden className="size-4" />
            </Link>
            {current && (
              <Button
                variant="danger"
                size="xs"
                onClick={() => {
                  remove.reset();
                  setEditor({ kind: "remove", base: current });
                }}
              >
                {t("energy.unlink")}
              </Button>
            )}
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
    </section>
  );
}
