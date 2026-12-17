import { useId, useMemo, useState } from "react";

import { DashboardPanelBody } from "@/components/statistics/dashboard-panel-body";
import { Figure } from "@/components/statistics/figure";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import {
  costDashboardText,
  costMetricClock,
  costPanelTemplates,
  panelTitle,
  PANEL_TEMPLATES,
  TOPIC_LABELS,
  TOPICS,
  type PanelDraft,
  type PanelTemplate,
  type PanelTopic,
} from "@/lib/dashboard-panels";
import { uiText } from "@/lib/locale";
import type { OverviewWindows } from "@/lib/statistics-overview";
import { cn } from "@/lib/utils";

function title(template: PanelTemplate) {
  return panelTitle({ ...template.panel, id: template.key });
}

function TemplateCard({
  template,
  checked,
  onToggle,
  windows,
  currency,
}: {
  template: PanelTemplate;
  checked: boolean;
  onToggle: () => void;
  windows: OverviewWindows | null;
  currency: string | null;
}) {
  const noteId = useId();
  return (
    <label
      className={cn(
        // Clipping, not scrolling, keeps the card's content height when the list scrolls.
        "flex cursor-action flex-col overflow-clip rounded-lg border bg-card",
        checked && "border-primary ring-2 ring-ring/20",
      )}
    >
      <span className="flex min-h-10 items-center gap-2 border-b bg-muted/30 px-3">
        <Checkbox
          checked={checked}
          onChange={onToggle}
          ariaLabel={title(template)}
          ariaDescribedBy={noteId}
          className="shrink-0"
        />
        <span className="text-sm font-semibold">{title(template)}</span>
      </span>
      {/* A preview is a picture of the panel: nothing inside it can take focus or a click. */}
      <span className="relative block h-32 shrink-0 overflow-hidden px-3 pt-2.5" aria-hidden inert>
        {template.panel.kind === "cost_report" ? (
          <Figure
            label={costMetricClock(template.panel.metric)}
            shown={null}
            note={costDashboardText("costDashboards.range", {
              days: template.panel.days,
              currency: template.panel.currency,
            })}
          />
        ) : (
          <DashboardPanelBody
            panel={{ ...template.panel, id: template.key }}
            windows={windows}
            currency={currency}
            preview
          />
        )}
        <span className="absolute inset-x-0 bottom-0 h-6 bg-gradient-to-t from-card to-transparent" />
      </span>
      <span id={noteId} className="mt-auto px-3 pt-2 pb-3 text-sm text-muted-foreground">
        {"note" in template ? uiText(template.note) : uiText("dashboards.costPreviewNote")}
      </span>
    </label>
  );
}

/**
 * Pick panels for a dashboard by topic, each previewed with the period's own
 * figures, and add the checked ones in one go.
 */
export function AddPanelsModal({
  open,
  room,
  admin,
  windows,
  currency,
  onClose,
  onAdd,
}: {
  open: boolean;
  /** How many more panels the dashboard holds. */
  room: number;
  /** Administrators also see the fleet panels only they may read. */
  admin: boolean;
  windows: OverviewWindows | null;
  currency: string | null;
  onClose: () => void;
  onAdd: (drafts: PanelDraft[]) => void;
}) {
  const [topic, setTopic] = useState<PanelTopic>("production");
  const [search, setSearch] = useState("");
  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set());
  const query = search.trim().toLocaleLowerCase();
  const offered = useMemo(
    () =>
      admin
        ? [...PANEL_TEMPLATES, ...costPanelTemplates(currency)]
        : PANEL_TEMPLATES.filter((template) => !template.admin),
    [admin, currency],
  );
  const shown = offered.filter((template) =>
    query ? title(template).toLocaleLowerCase().includes(query) : template.topic === topic,
  );
  const close = () => {
    setPicked(new Set());
    setSearch("");
    onClose();
  };
  const toggle = (key: string) =>
    setPicked((current) => {
      const next = new Set(current);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  const selected = offered.filter((template) => picked.has(template.key));
  const tooMany = selected.length > room;
  return (
    <Modal
      open={open}
      onClose={close}
      title={uiText("dashboards.addPanels")}
      className="max-w-5xl [@media(max-height:32rem)]:overflow-y-auto"
      bodyClassName="p-0 [@media(max-height:32rem)]:shrink-0 [@media(max-height:32rem)]:overflow-visible"
      footer={
        <div className="flex w-full flex-wrap items-center justify-between gap-3">
          <span className={cn("text-sm text-muted-foreground", tooMany && "text-destructive")}>
            {tooMany
              ? uiText("dashboards.roomLeft", { count: room })
              : uiText("dashboards.previewNote")}
          </span>
          <div className="flex flex-wrap gap-2">
            <Button type="button" variant="outline" onClick={close}>
              {uiText("Cancel")}
            </Button>
            <Button
              type="button"
              disabled={selected.length === 0 || tooMany}
              onClick={() => {
                onAdd(selected.map((template) => template.panel));
                close();
              }}
            >
              {uiText("dashboards.addCount", { count: selected.length })}
            </Button>
          </div>
        </div>
      }
    >
      <div className="grid md:grid-cols-[13rem_minmax(0,1fr)] md:[@media(height>32rem)]:h-[34rem] md:[@media(height>32rem)]:max-h-[70dvh]">
        <div className="grid grid-cols-2 content-start gap-0.5 border-b bg-muted/30 p-3 min-[480px]:grid-cols-3 md:flex md:flex-col md:border-r md:border-b-0">
          <Input
            type="search"
            aria-label={uiText("dashboards.searchPanels")}
            placeholder={uiText("dashboards.searchPanels")}
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            className="col-span-full mb-2 h-8"
          />
          {TOPICS.map((key) => (
            <button
              key={key}
              type="button"
              aria-pressed={!query && topic === key}
              onClick={() => {
                setSearch("");
                setTopic(key);
              }}
              className={cn(
                "flex min-h-9 items-center justify-between gap-1 rounded-md px-2 py-1 text-start text-field font-medium wrap-anywhere hover:bg-muted md:min-h-8 md:px-2.5 md:text-sm",
                !query && topic === key && "bg-accent",
              )}
            >
              <span>{uiText(TOPIC_LABELS[key])}</span>
              <span className="font-mono text-xs text-muted-foreground">
                {offered.filter((template) => template.topic === key).length}
              </span>
            </button>
          ))}
        </div>
        <div className="grid min-h-0 content-start gap-3 bg-background p-4 sm:grid-cols-2 md:[@media(height>32rem)]:overflow-y-auto">
          {shown.length ? (
            shown.map((template) => (
              <TemplateCard
                key={template.key}
                template={template}
                checked={picked.has(template.key)}
                onToggle={() => toggle(template.key)}
                windows={windows}
                currency={currency}
              />
            ))
          ) : (
            <p className="text-sm text-muted-foreground">{uiText("dashboards.noMatch")}</p>
          )}
        </div>
      </div>
    </Modal>
  );
}
