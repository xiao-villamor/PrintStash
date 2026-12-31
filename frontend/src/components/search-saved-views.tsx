import { useState } from "react";
import { SavedViewChoiceDialog } from "@/components/saved-view-choice-dialog";
import { SavedViewSelector } from "@/components/saved-view-selector";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { savedViewCopyName, useSavedViewChoice } from "@/features/library/saved-view-choice";
import { useSavedViews, type SavedViewCommand } from "@/features/library/saved-views";
import { useI18n } from "@/lib/i18n";
import { toast } from "@/lib/toast";
import type { SavedViewFilters } from "@/types";

export function SearchSavedViews({
  filters,
  onSelect,
}: {
  filters: SavedViewFilters;
  onSelect: (filters: SavedViewFilters) => void;
}) {
  const { t } = useI18n();
  const { query, views, mutation } = useSavedViews(true);
  const choice = useSavedViewChoice(mutation.mutateAsync);
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [saving, setSaving] = useState<"idle" | "busy" | "failed">("idle");
  async function save() {
    if (!name.trim()) return;
    setSaving("busy");
    try {
      await mutation.mutateAsync({ kind: "create", name: name.trim(), filters });
      setOpen(false);
      setName("");
      setSaving("idle");
    } catch {
      setSaving("failed");
    }
  }
  async function change(command: SavedViewCommand) {
    try {
      await mutation.mutateAsync(command);
    } catch (error) {
      toast.error(error);
      throw error;
    }
  }
  return (
    <>
      <SavedViewChoiceDialog choice={choice} />
      <SavedViewSelector
        readState={
          query.isError
            ? { status: "error", retry: () => void query.refetch() }
            : query.isPending
              ? { status: "loading" }
              : { status: "ready" }
        }
        views={views}
        activeId={null}
        onSelect={(view) => choice.settle(view, (settled) => onSelect(settled.filters))}
        onCreate={() => setOpen(true)}
        onUpdate={(view) => change({ kind: "update", id: view.id, payload: { filters } })}
        onRename={(view, next) => change({ kind: "update", id: view.id, payload: { name: next } })}
        onDuplicate={async (view) =>
          choice.settle(
            view,
            (settled) =>
              void change({
                kind: "create",
                name: savedViewCopyName(settled.name, views),
                filters: settled.filters,
              }).catch(() => {}),
          )
        }
        onDelete={(view) => change({ kind: "delete", id: view.id })}
      />
      <Modal open={open} onClose={() => setOpen(false)} title={t("aiSearch.saveView")}>
        <form
          className="space-y-4"
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
        >
          <label className="field-label">
            {t("aiSearch.viewName")}
            <Input value={name} onChange={(event) => setName(event.target.value)} maxLength={128} />
          </label>
          {saving === "failed" && (
            <p role="alert" className="text-sm text-destructive">
              {t("aiSearch.saveViewError")}
            </p>
          )}
          <Button type="submit" loading={saving === "busy"} disabled={!name.trim()}>
            {t("aiSearch.saveView")}
          </Button>
        </form>
      </Modal>
    </>
  );
}
