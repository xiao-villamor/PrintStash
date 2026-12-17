/**
 * The week's printer utilization, drawn by the same heatmap as Printers
 * analytics so both screens read alike. Administrators only, like that view.
 */
import { Activity } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { UtilizationHeatmap } from "@/components/fleet-analytics";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { fleetHistoryOptions, isFleetHistory } from "@/lib/queries/fleet-history";
import { Note, Panel, ReadError } from "../panel";
import { WidgetLoading } from "./row-link";

export function UtilizationWidget() {
  const { t } = useI18n();
  const { user, verified } = useAuth();
  const enabled = verified === true && !!user?.is_superuser;
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const history = useQuery({ ...fleetHistoryOptions("7d", tz), enabled });
  if (history.isError) {
    return (
      <Panel title={t("fleet.utilization")}>
        <ReadError message={t("stats.seriesUnavailable")} retry={() => void history.refetch()} />
      </Panel>
    );
  }
  if (history.isPending) {
    return (
      <Panel title={t("fleet.utilization")}>
        <WidgetLoading />
      </Panel>
    );
  }
  // Without telemetry, or without printers, the week has nothing to draw.
  if (!isFleetHistory(history.data) || history.data.rows.length === 0) {
    return (
      <Panel title={t("fleet.utilization")}>
        <Note icon={Activity}>{t("workshop.noUtilization")}</Note>
      </Panel>
    );
  }
  return (
    <div className="h-full min-h-0 min-w-0 overflow-hidden rounded-lg">
      <UtilizationHeatmap data={history.data} period="7d" tz={tz} fill />
    </div>
  );
}
