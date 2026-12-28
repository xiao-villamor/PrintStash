import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { Download, LayoutDashboard, Plus } from "lucide-react";

import { AddPanelsModal } from "@/components/statistics/add-panels-modal";
import { useSeries } from "@/components/statistics/catalog-queries";
import { DashboardGrid } from "@/components/statistics/dashboard-grid";
import { useScopeChoices } from "@/components/statistics/use-scope-choices";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { Skeleton } from "@/components/ui/skeleton";
import type { StatsRange } from "@/lib/stats-range";
import {
  exportDashboard,
  getOverview,
  resetOverview,
  saveOverview,
  type DashboardPanel,
  type Overview,
} from "@/lib/api/dashboards";
import { placePanels } from "@/lib/dashboard-panels";
import { UNSCOPED } from "@/lib/dashboard-scope";
import { saveJsonFile } from "@/lib/json-file";
import { uiText } from "@/lib/locale";
import { overviewWindows } from "@/lib/statistics-overview";
import { toast } from "@/lib/toast";

const MAX_PANELS = 24;
const OVERVIEW = ["statistics-overview-layout"] as const;

/**
 * The Statistics overview as the user's own dashboard: the default panels
 * until they add, move, resize or remove one, and back to them on reset.
 * Without the analytics projection it renders `fallback`.
 */
export function OverviewDashboard({
  range,
  currency,
  fallback,
  onFallbackChange,
}: {
  range: StatsRange;
  currency: string | null;
  fallback: ReactNode;
  /** Told whether the legacy overview is showing, for controls that only apply to it. */
  onFallbackChange?: (showing: boolean) => void;
}) {
  const client = useQueryClient();
  const windows = overviewWindows(range, new Date());
  const choices = useScopeChoices(windows);
  const [adding, setAdding] = useState(false);
  const [resetting, setResetting] = useState(false);
  // The default overview's first chart reads this series, so the probe costs nothing extra.
  const probe = useSeries("print_outcomes", windows?.current, windows ? "day" : "month", UNSCOPED);
  const overview = useQuery({
    queryKey: OVERVIEW,
    queryFn: ({ signal }) => getOverview({ signal }),
  });
  // All history reads the same catalog panels, without a period to compare with.
  const showingFallback = probe.data !== undefined && "status" in probe.data;
  useEffect(() => onFallbackChange?.(showingFallback), [onFallbackChange, showingFallback]);

  const save = useMutation({
    mutationFn: (panels: DashboardPanel[]) => saveOverview(panels),
    onMutate: (panels) =>
      client.setQueryData<Overview>(OVERVIEW, (current) =>
        current ? { panels, customized: true } : current,
      ),
    onSuccess: (stored) => client.setQueryData(OVERVIEW, stored),
    onError: () => void client.invalidateQueries({ queryKey: OVERVIEW }),
  });
  const reset = useMutation({
    mutationFn: resetOverview,
    onSuccess: (stored) => {
      client.setQueryData(OVERVIEW, stored);
      setResetting(false);
    },
  });

  const exporting = useMutation({
    mutationFn: () => exportDashboard("overview"),
    onSuccess: (file) => saveJsonFile(file, file.name),
    onError: (error) => toast.error(error),
  });

  if (showingFallback) return fallback;
  if (overview.isError)
    return (
      <Card>
        <ErrorState
          layout="block"
          message={uiText("Failed to load statistics.")}
          retryLabel={uiText("Retry")}
          onRetry={() => void overview.refetch()}
        />
      </Card>
    );
  if (overview.isPending)
    return (
      <div className="flex flex-col gap-4" aria-busy>
        <Skeleton className="h-16" />
        <Skeleton className="h-72" />
      </div>
    );

  const { panels, customized } = overview.data;
  const room = MAX_PANELS - panels.length;
  const addPanels = (
    <Button
      type="button"
      size="sm"
      className="pointer-coarse:h-11"
      disabled={room <= 0}
      onClick={() => setAdding(true)}
    >
      <Plus aria-hidden className="size-4" />
      {uiText("dashboards.addPanels")}
    </Button>
  );

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap justify-end gap-2">
        {customized && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="pointer-coarse:h-11"
            onClick={() => setResetting(true)}
          >
            {uiText("dashboards.resetOverview")}
          </Button>
        )}
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="pointer-coarse:h-11"
          loading={exporting.isPending}
          onClick={() => exporting.mutate()}
        >
          <Download aria-hidden className="size-4" />
          {uiText("Export")}
        </Button>
        {addPanels}
      </div>
      {save.isError && (
        <p role="alert" className="text-sm text-destructive">
          {uiText("dashboards.saveFailed")}
        </p>
      )}
      {panels.length ? (
        <DashboardGrid
          label={uiText("dashboards.overview")}
          panels={panels}
          windows={windows}
          currency={currency}
          choices={choices}
          onChange={(next) => save.mutate(next)}
        />
      ) : (
        <Card className="animate-panel-in">
          <EmptyState
            icon={LayoutDashboard}
            title={uiText("dashboards.overviewEmpty")}
            description={uiText("dashboards.emptyDescription")}
            action={addPanels}
          />
        </Card>
      )}
      <AddPanelsModal
        open={adding}
        room={room}
        admin={choices.admin}
        windows={windows}
        currency={currency}
        onClose={() => setAdding(false)}
        onAdd={(drafts) => save.mutate([...panels, ...placePanels(drafts, panels)])}
      />
      <ConfirmModal
        open={resetting}
        onClose={() => setResetting(false)}
        onConfirm={() => reset.mutate()}
        busy={reset.isPending}
        title={uiText("dashboards.resetTitle")}
        description={uiText("dashboards.resetDescription")}
        confirmLabel={uiText("dashboards.resetOverview")}
      />
    </div>
  );
}
