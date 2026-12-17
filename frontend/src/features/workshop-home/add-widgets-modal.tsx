/**
 * Pick widgets for Home by topic or by name, and add the checked ones in one
 * go. A widget already on Home stays listed, marked as placed, so the list
 * always shows everything the account can have.
 */
import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { HOME_WIDGETS, type HomeWidget } from "@/lib/api/home";
import { useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";
import { TOPIC_LABEL, WIDGETS, WIDGET_TOPICS, type WidgetTopic } from "./widgets/registry";

export function AddWidgetsModal({
  open,
  admin,
  placed,
  onClose,
  onAdd,
}: {
  open: boolean;
  /** Administrators also see the widgets only they may read. */
  admin: boolean;
  placed: readonly HomeWidget[];
  onClose: () => void;
  onAdd: (widgets: HomeWidget[]) => void;
}) {
  const { t } = useI18n();
  const [topic, setTopic] = useState<WidgetTopic>("library");
  const [search, setSearch] = useState("");
  const [picked, setPicked] = useState<ReadonlySet<HomeWidget>>(new Set());
  const query = search.trim().toLocaleLowerCase();
  const offered = HOME_WIDGETS.filter((widget) => admin || !WIDGETS[widget].admin);
  const shown = offered.filter((widget) =>
    query
      ? [WIDGETS[widget].title, WIDGETS[widget].description].some((key) =>
          t(key).toLocaleLowerCase().includes(query),
        )
      : WIDGETS[widget].topic === topic,
  );
  const close = () => {
    setPicked(new Set());
    setSearch("");
    onClose();
  };
  const toggle = (widget: HomeWidget) =>
    setPicked((current) => {
      const next = new Set(current);
      if (next.has(widget)) next.delete(widget);
      else next.add(widget);
      return next;
    });
  // Added in the order the dialog lists them, so Home fills the same way.
  const selected = offered.filter((widget) => picked.has(widget));
  return (
    <Modal
      open={open}
      onClose={close}
      title={t("workshop.grid.addTitle")}
      className="max-w-4xl"
      bodyClassName="p-0"
      footer={
        <div className="flex w-full flex-wrap items-center justify-end gap-2">
          <Button type="button" variant="outline" onClick={close}>
            {t("Cancel")}
          </Button>
          <Button
            type="button"
            disabled={selected.length === 0}
            onClick={() => {
              onAdd(selected);
              close();
            }}
          >
            {selected.length === 0
              ? t("workshop.grid.add")
              : t("workshop.grid.addCount", {
                  count: selected.length,
                  value1: String(selected.length),
                })}
          </Button>
        </div>
      }
    >
      <div className="grid h-[30rem] max-h-[70vh] md:grid-cols-[13rem_minmax(0,1fr)]">
        <div className="flex flex-col gap-0.5 border-b bg-muted/30 p-3 md:border-r md:border-b-0">
          <Input
            type="search"
            aria-label={t("workshop.grid.search")}
            placeholder={t("workshop.grid.search")}
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            className="mb-2 h-8"
          />
          {WIDGET_TOPICS.map((key) => (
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
              <span>{t(TOPIC_LABEL[key])}</span>
              <span className="font-mono text-xs text-muted-foreground">
                {offered.filter((widget) => WIDGETS[widget].topic === key).length}
              </span>
            </button>
          ))}
        </div>
        <div className="grid min-h-0 content-start gap-3 overflow-y-auto bg-background p-4 sm:grid-cols-2">
          {shown.length ? (
            shown.map((widget) => (
              <WidgetCard
                key={widget}
                widget={widget}
                placed={placed.includes(widget)}
                checked={picked.has(widget)}
                onToggle={() => toggle(widget)}
              />
            ))
          ) : (
            <p className="text-sm text-muted-foreground">{t("workshop.grid.noMatch")}</p>
          )}
        </div>
      </div>
    </Modal>
  );
}

function WidgetCard({
  widget,
  placed,
  checked,
  onToggle,
}: {
  widget: HomeWidget;
  placed: boolean;
  checked: boolean;
  onToggle: () => void;
}) {
  const { t } = useI18n();
  const noteId = useId();
  const { icon: Icon, title, description } = WIDGETS[widget];
  return (
    <label
      className={cn(
        "flex items-start gap-3 rounded-lg border bg-card p-3",
        placed ? "opacity-65" : "cursor-action hover:border-border-strong",
        checked && "border-primary ring-2 ring-ring/20",
      )}
    >
      <span className="grid size-9 shrink-0 place-items-center rounded-md bg-muted text-muted-foreground">
        <Icon aria-hidden className="size-4" />
      </span>
      <span className="grid min-w-0 flex-1 gap-0.5">
        <span className="text-sm font-semibold">{t(title)}</span>
        <span id={noteId} className="text-xs text-muted-foreground">
          {t(description)}
          {placed && (
            <>
              {" "}
              <span className="font-medium text-foreground">{t("workshop.grid.onHome")}</span>
            </>
          )}
        </span>
      </span>
      <Checkbox
        checked={placed || checked}
        disabled={placed}
        onChange={onToggle}
        ariaLabel={t(title)}
        ariaDescribedBy={noteId}
        className="mt-0.5 shrink-0"
      />
    </label>
  );
}
