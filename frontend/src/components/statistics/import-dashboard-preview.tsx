import { useId, useState } from "react";

import { CostDashboardAccess } from "@/components/statistics/cost-dashboard-panel";
import { DashboardPanelBody } from "@/components/statistics/dashboard-panel-body";
import { RevealMore } from "@/components/statistics/reveal-more";
import { Card } from "@/components/ui/card";
import type { DashboardPanel } from "@/lib/api/dashboards";
import {
  placedPanel,
  SUBJECT_COPY,
  subjectTitle,
  type ImportSubject,
  type ImportTargets,
} from "@/lib/dashboard-import";
import { panelTitle } from "@/lib/dashboard-panels";
import { uiText } from "@/lib/locale";
import type { OverviewWindows } from "@/lib/statistics-overview";
import { cn } from "@/lib/utils";

const BATCH = 12;
const SPAN = {
  1: "",
  2: "@min-[40rem]/preview:col-span-2",
  3: "@min-[40rem]/preview:col-span-2 @min-[64rem]/preview:col-span-3",
} as const;

function PreviewPanel({
  panel,
  subjects,
  targets,
  windows,
  currency,
}: {
  panel: DashboardPanel;
  subjects: readonly ImportSubject[];
  targets: ImportTargets;
  windows: OverviewWindows | null;
  currency: string | null;
}) {
  const placed = placedPanel(panel, subjects, targets);
  return (
    <Card className="@container/panel flex h-full min-w-0 flex-col overflow-hidden">
      <h4 className="flex min-h-10 items-center border-b bg-muted/30 px-4 py-1.5 text-sm font-semibold wrap-anywhere">
        {panelTitle(panel)}
      </h4>
      <div className={cn("flex flex-1 flex-col", panel.kind === "summary" ? "p-0" : "p-4")}>
        {"panel" in placed ? (
          <DashboardPanelBody panel={placed.panel} windows={windows} currency={currency} />
        ) : (
          <div className="m-auto py-6 text-center text-sm">
            <p className="font-medium wrap-anywhere">{subjectTitle(placed.waitsFor)}</p>
            <p className="text-muted-foreground">
              {uiText(SUBJECT_COPY[placed.waitsFor.kind].pick)}
            </p>
          </div>
        )}
      </div>
    </Card>
  );
}

/** The dashboard as it will read here, drawn from this vault's own figures. */
export function ImportDashboardPreview({
  panels,
  subjects,
  targets,
  windows,
  currency,
}: {
  panels: readonly DashboardPanel[];
  subjects: readonly ImportSubject[];
  targets: ImportTargets;
  windows: OverviewWindows | null;
  currency: string | null;
}) {
  const headingId = useId();
  const [shown, setShown] = useState(BATCH);
  return (
    <section aria-labelledby={headingId} className="@container/preview min-w-0 space-y-3">
      <h3 id={headingId} className="text-sm font-medium">
        {uiText("Preview")}
      </h3>
      <CostDashboardAccess>
        <ol
          aria-labelledby={headingId}
          className="grid gap-4 @min-[40rem]/preview:grid-cols-2 @min-[64rem]/preview:grid-cols-3"
        >
          {panels.slice(0, shown).map((panel) => (
            <li key={panel.id} className={cn("min-w-0", SPAN[panel.width])}>
              <PreviewPanel
                panel={panel}
                subjects={subjects}
                targets={targets}
                windows={windows}
                currency={currency}
              />
            </li>
          ))}
        </ol>
      </CostDashboardAccess>
      {shown < panels.length && (
        <RevealMore shown={shown} onReach={() => setShown(shown + BATCH)} />
      )}
    </section>
  );
}
