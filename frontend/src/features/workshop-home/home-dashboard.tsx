/**
 * Home's widgets on a twelve-column grid the account arranges for itself.
 * Customize opens a draft: handles move and resize each widget on the grid,
 * by pointer or by arrow keys. Done stores the draft for the account, and
 * Cancel drops it. Narrow screens stack the widgets in reading order and
 * offer no editing.
 */
import { ChevronDown, LayoutGrid, Plus } from "lucide-react";
import { useState } from "react";
import { DropdownMenu } from "@printstash/ui";
import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { useI18n } from "@/lib/i18n";
import { Note, ReadError } from "./panel";
import { WIDGETS } from "./widgets/registry";
import { GAP, ROW, addWidget, inReadingOrder } from "./grid/layout";
import type { HomeEditor } from "./use-home-editor";
import { WidgetGrid } from "./grid/widget-grid";

function span(rows: number) {
  return rows * ROW + (rows - 1) * GAP;
}

/** Customize while viewing; while editing, add widgets, restore the default, and finish. */
export function HomeEditActions({ editor }: { editor: HomeEditor }) {
  const { t } = useI18n();
  const [adding, setAdding] = useState(false);
  const [restoring, setRestoring] = useState(false);
  if (!editor.wide || !editor.layout.data) return null;
  if (!editor.editing) {
    return (
      <Button type="button" variant="outline" size="sm" onClick={editor.start}>
        <LayoutGrid className="size-4" aria-hidden />
        {t("Customize")}
      </Button>
    );
  }
  return (
    <>
      <DropdownMenu
        open={adding}
        onOpenChange={setAdding}
        aria-label={t("workshop.grid.add")}
        portal
        align="end"
        trigger={
          <Button
            type="button"
            variant="outline"
            size="sm"
            data-menu-trigger
            aria-haspopup="menu"
            aria-expanded={adding}
            disabled={editor.addable.length === 0}
            onClick={() => setAdding(!adding)}
          >
            <Plus className="size-4" aria-hidden />
            {t("workshop.grid.add")}
            <ChevronDown className="size-3.5" aria-hidden />
          </Button>
        }
        contentClassName="min-w-56 border border-border-strong bg-popover p-1 text-popover-foreground shadow-lg"
      >
        {editor.addable.map((widget) => (
          <Button
            key={widget}
            type="button"
            role="menuitem"
            variant="ghost"
            size="sm"
            className="w-full justify-start"
            onClick={() => {
              setAdding(false);
              editor.change(addWidget(editor.shown, widget));
              editor.announce(t("workshop.grid.added", { name: t(WIDGETS[widget].title) }));
            }}
          >
            {t(WIDGETS[widget].title)}
          </Button>
        ))}
      </DropdownMenu>
      {editor.customized && (
        <Button type="button" variant="outline" size="sm" onClick={() => setRestoring(true)}>
          {t("workshop.grid.restore")}
        </Button>
      )}
      <Button type="button" variant="outline" size="sm" onClick={editor.cancel}>
        {t("Cancel")}
      </Button>
      <Button
        type="button"
        size="sm"
        loading={editor.save.isPending}
        disabled={editor.save.isPending}
        onClick={editor.finish}
      >
        {t("Done")}
      </Button>
      <ConfirmModal
        open={restoring}
        onClose={() => setRestoring(false)}
        onConfirm={() => editor.reset.mutate(undefined, { onSuccess: () => setRestoring(false) })}
        busy={editor.reset.isPending}
        title={t("workshop.grid.restoreTitle")}
        description={t("workshop.grid.restoreDescription")}
        confirmLabel={t("workshop.grid.restore")}
      />
    </>
  );
}

export function HomeDashboard({ editor }: { editor: HomeEditor }) {
  const { t } = useI18n();
  const { layout, shown, wide } = editor;
  if (layout.isError) {
    return (
      <ReadError message={t("workshop.grid.unavailable")} retry={() => void layout.refetch()} />
    );
  }
  // The arrangement is one small read; the widgets draw once it answers.
  if (!layout.data) return null;
  return (
    <>
      {editor.save.isError && (
        <p role="alert" className="text-sm text-destructive">
          {t("workshop.grid.saveFailed")}
        </p>
      )}
      <p className="sr-only" aria-live="polite" aria-atomic="true">
        {editor.announcement}
      </p>
      {shown.length === 0 ? (
        <div className="rounded-lg border border-dashed border-border">
          <Note icon={LayoutGrid}>
            {t(wide ? "workshop.grid.empty" : "workshop.grid.emptyNarrow")}
          </Note>
        </div>
      ) : wide ? (
        <WidgetGrid editor={editor} />
      ) : (
        <div className="grid gap-4">
          {inReadingOrder(shown).map((item) => {
            const { Component } = WIDGETS[item.widget];
            return (
              <div key={item.widget} className="min-w-0" style={{ height: span(item.h) }}>
                <Component />
              </div>
            );
          })}
        </div>
      )}
    </>
  );
}
