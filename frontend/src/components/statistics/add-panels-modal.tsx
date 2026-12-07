import { useId, useMemo, useState } from "react";

import { DashboardPanelBody } from "@/components/statistics/dashboard-panel-body";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import {
  panelTitle,
  PANEL_TEMPLATES,
  TOPICS,
  type PanelDraft,
  type PanelTemplate,
  type PanelTopic,
} from "@/lib/dashboard-panels";
import { uiText, type MessageKey } from "@/lib/locale";
import type { OverviewWindows } from "@/lib/statistics-overview";
import { cn } from "@/lib/utils";

const TOPIC_LABELS = {
  production: "dashboards.topic.production",
  quality: "dashboards.topic.quality",
  cost: "dashboards.topic.cost",
  materials: "dashboards.topic.materials",
} satisfies Record<PanelTopic, MessageKey>;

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
        "flex cursor-action flex-col overflow-hidden rounded-lg border bg-card",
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
      <span className="block px-3 pt-2.5" aria-hidden>
        <DashboardPanelBody
          panel={{ ...template.panel, id: template.key }}
          windows={windows}
          currency={currency}
          preview
        />
      </span>
      <span id={noteId} className="px-3 pt-1 pb-3 text-sm text-muted-foreground">
        {uiText(template.note)}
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
  windows,
  currency,
  onClose,
  onAdd,
}: {
  open: boolean;
  /** How many more panels the dashboard holds. */
  room: number;
  windows: OverviewWindows | null;
  currency: string | null;
  onClose: () => void;
  onAdd: (drafts: PanelDraft[]) => void;
}) {
  const [topic, setTopic] = useState<PanelTopic>("production");
  const [search, setSearch] = useState("");
  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set());
  const query = search.trim().toLocaleLowerCase();
  const shown = useMemo(
    () =>
      PANEL_TEMPLATES.filter((template) =>
        query ? title(template).toLocaleLowerCase().includes(query) : template.topic === topic,
      ),
    [query, topic],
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
  const tooMany = picked.size > room;
  return (
    <Modal
      open={open}
      onClose={close}
      title={uiText("dashboards.addPanels")}
      className="max-w-5xl"
      bodyClassName="p-0"
      footer={
        <div className="flex w-full flex-wrap items-center justify-between gap-3">
          <span className={cn("text-sm text-muted-foreground", tooMany && "text-destructive")}>
            {tooMany
              ? uiText("dashboards.roomLeft", { count: room })
              : uiText("dashboards.previewNote")}
          </span>
          <div className="flex gap-2">
            <Button type="button" variant="outline" onClick={close}>
              {uiText("Cancel")}
            </Button>
            <Button
              type="button"
              disabled={picked.size === 0 || tooMany}
              onClick={() => {
                onAdd(
                  PANEL_TEMPLATES.filter((template) => picked.has(template.key)).map(
                    (template) => template.panel,
                  ),
                );
                close();
              }}
            >
              {uiText("dashboards.addCount", { count: picked.size })}
            </Button>
          </div>
        </div>
      }
    >
      <div className="grid min-h-[28rem] md:grid-cols-[13rem_minmax(0,1fr)]">
        <div className="flex flex-col gap-0.5 border-b bg-muted/30 p-3 md:border-r md:border-b-0">
          <Input
            type="search"
            aria-label={uiText("dashboards.searchPanels")}
            placeholder={uiText("dashboards.searchPanels")}
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            className="mb-2 h-8"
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
                "flex h-8 items-center justify-between rounded-md px-2.5 text-sm font-medium hover:bg-muted",
                !query && topic === key && "bg-accent",
              )}
            >
              <span>{uiText(TOPIC_LABELS[key])}</span>
              <span className="font-mono text-xs text-muted-foreground">
                {PANEL_TEMPLATES.filter((template) => template.topic === key).length}
              </span>
            </button>
          ))}
        </div>
        <div className="grid content-start gap-3 bg-background p-4 sm:grid-cols-2">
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
