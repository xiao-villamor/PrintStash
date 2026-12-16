/**
 * The week's printer utilization, drawn by the same heatmap as Printers
 * analytics so both screens read alike. Administrators only, like that view.
 */
import { useQuery } from "@tanstack/react-query";
import { UtilizationHeatmap } from "@/components/fleet-analytics";
import { Skeleton } from "@/components/ui/skeleton";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { fleetHistoryOptions, isFleetHistory } from "@/lib/queries/fleet-history";
import { Panel, ReadError } from "./panel";

export function WorkshopUtilization() {
  const { t } = useI18n();
  const { user, verified } = useAuth();
  const enabled = verified === true && !!user?.is_superuser;
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const history = useQuery({ ...fleetHistoryOptions("7d", tz), enabled });
  if (!enabled) return null;
  if (history.isError) {
    return (
      <Panel title={t("fleet.utilization")}>
        <ReadError message={t("stats.seriesUnavailable")} retry={() => void history.refetch()} />
      </Panel>
    );
  }
  if (history.isPending) {
    return <Skeleton role="status" aria-label={t("Loading…")} className="h-52 rounded-lg" />;
  }
  // Without telemetry, or without printers, the week has nothing to show.
  if (!isFleetHistory(history.data) || history.data.rows.length === 0) return null;
  return <UtilizationHeatmap data={history.data} period="7d" tz={tz} />;
}
