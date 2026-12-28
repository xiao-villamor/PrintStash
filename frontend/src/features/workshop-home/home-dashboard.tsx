/**
 * Home's widgets on a twelve-column grid the account arranges for itself.
 * Customize opens a draft: handles move and resize each widget on the grid,
 * by pointer or by arrow keys. Done stores the draft for the account, and
 * Cancel drops it. Narrow screens stack the widgets in reading order and
 * offer no editing.
 */
import { LayoutGrid, Plus } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { useI18n } from "@/lib/i18n";
import { AddWidgetsModal } from "./add-widgets-modal";
import { HomeLayoutMenu, HomeLayoutProposal } from "./layout-file";
import { Note, ReadError } from "./panel";
import { StorageNotice } from "./storage-notice";
import { WIDGETS } from "./widgets/registry";
import { addWidget } from "./grid/layout";
import type { HomeEditor } from "./use-home-editor";
import { WidgetGrid } from "./grid/widget-grid";

/** Customize while viewing; while editing, add widgets, restore the default, and finish. */
export function HomeEditActions({ editor }: { editor: HomeEditor }) {
  const { t } = useI18n();
  const [adding, setAdding] = useState(false);
  const [restoring, setRestoring] = useState(false);
  if (!editor.wide || !editor.layout.data) return null;
  if (!editor.editing) {
    return (
      <>
        <Button type="button" variant="outline" size="sm" onClick={editor.start}>
          <LayoutGrid className="size-4" aria-hidden />
          {t("Customize")}
        </Button>
        <HomeLayoutMenu editor={editor} />
      </>
    );
  }
  return (
    <>
      <Button
        type="button"
        variant="outline"
        size="sm"
        aria-haspopup="dialog"
        disabled={editor.addable.length === 0}
        onClick={() => setAdding(true)}
      >
        <Plus className="size-4" aria-hidden />
        {t("workshop.grid.add")}
      </Button>
      <AddWidgetsModal
        open={adding}
        admin={editor.admin}
        placed={editor.shown.map((item) => item.widget)}
        onClose={() => setAdding(false)}
        onAdd={(widgets) => {
          editor.change(widgets.reduce(addWidget, editor.shown));
          editor.announce(
            t("workshop.grid.added", {
              name: widgets.map((widget) => t(WIDGETS[widget].title)).join(", "),
            }),
          );
        }}
      />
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
      <HomeLayoutProposal editor={editor} />
      {editor.leftOut && (
        <div role="status" className="space-y-1 text-sm text-muted-foreground">
          <p>{t("workshop.layout.previewing")}</p>
          {editor.leftOut.length > 0 && (
            <p>
              {t("workshop.layout.leftOut", {
                names: editor.leftOut.map((widget) => t(WIDGETS[widget].title)).join(", "),
              })}
            </p>
          )}
        </div>
      )}
      <p className="sr-only" aria-live="polite" aria-atomic="true">
        {editor.announcement}
      </p>
      {!shown.some(({ widget }) => widget === "attention") && <StorageNotice />}
      {shown.length === 0 ? (
        <div className="rounded-lg border border-dashed border-border">
          <Note icon={LayoutGrid}>
            {t(wide ? "workshop.grid.empty" : "workshop.grid.emptyNarrow")}
          </Note>
        </div>
      ) : (
        <WidgetGrid editor={editor} />
      )}
    </>
  );
}
