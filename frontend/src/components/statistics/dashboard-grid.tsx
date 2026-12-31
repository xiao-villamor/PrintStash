import { useState, type DragEvent } from "react";

import { CostDashboardAccess } from "@/components/statistics/cost-dashboard-panel";
import { DashboardPanelCard, type ScopeChoices } from "@/components/statistics/dashboard-panel";
import type { DashboardPanel } from "@/lib/api/dashboards";
import { movePanel, removePanel, replacePanel } from "@/lib/dashboard-panels";
import type { OverviewWindows } from "@/lib/statistics-overview";
import { cn } from "@/lib/utils";

const SPAN = {
  1: "",
  2: "@min-[54rem]/page:col-span-2",
  3: "@min-[54rem]/page:col-span-3",
} as const;

/**
 * A dashboard's panels in a three-column grid: each edited in its header,
 * moved by dragging its handle or from its menu, and every change handed to
 * `onChange` as the whole new list. `shown` draws only the first panels of a
 * long list; moves and removals still count positions in the whole list.
 */
export function DashboardGrid({
  label,
  panels,
  shown,
  windows,
  currency,
  choices,
  onChange,
}: {
  label: string;
  panels: DashboardPanel[];
  /** How many leading panels to draw; every panel when omitted. */
  shown?: number;
  windows: OverviewWindows | null;
  currency: string | null;
  choices: ScopeChoices;
  onChange: (panels: DashboardPanel[]) => void;
}) {
  const [editing, setEditing] = useState<string | null>(null);
  const [dragging, setDragging] = useState<string | null>(null);
  const dropOn = (index: number) => (event: DragEvent<HTMLElement>) => {
    event.preventDefault();
    if (dragging) onChange(movePanel(panels, dragging, index));
    setDragging(null);
  };
  return (
    <CostDashboardAccess>
      <ol aria-label={label} className="grid gap-4 @min-[54rem]/page:grid-cols-3">
        {panels.slice(0, shown ?? panels.length).map((panel, index) => {
          return (
            <li
              key={panel.id}
              className={cn("min-w-0", SPAN[panel.width])}
              onDragOver={(event) => {
                if (dragging) event.preventDefault();
              }}
              onDrop={dropOn(index)}
            >
              <DashboardPanelCard
                panel={panel}
                windows={windows}
                currency={currency}
                choices={choices}
                editing={editing === panel.id}
                first={index === 0}
                last={index === panels.length - 1}
                dragging={dragging === panel.id}
                onEdit={() => setEditing(panel.id)}
                onDone={() => setEditing(null)}
                onChange={(next) => onChange(replacePanel(panels, next))}
                onMove={(offset) => onChange(movePanel(panels, panel.id, index + offset))}
                onRemove={() => {
                  if (editing === panel.id) setEditing(null);
                  onChange(removePanel(panels, panel.id));
                }}
                onDragStart={(event) => {
                  event.dataTransfer.effectAllowed = "move";
                  event.dataTransfer.setData("text/plain", panel.id);
                  setDragging(panel.id);
                }}
                onDragEnd={() => setDragging(null)}
              />
            </li>
          );
        })}
      </ol>
    </CostDashboardAccess>
  );
}
