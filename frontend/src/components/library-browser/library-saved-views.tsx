import { useEffect, useRef } from "react";
import { SavedViewChoiceDialog } from "@/components/saved-view-choice-dialog";
import { SavedViewSelector } from "@/components/saved-view-selector";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { uiText } from "@/lib/locale";
import type { LibrarySavedViews } from "./use-library-saved-views";

/** One menu in two places: the navigation rail when it offers a host, else the sidebar. */
export function LibrarySavedViewsMenu({
  savedViews,
  rail,
}: {
  savedViews: LibrarySavedViews;
  rail: boolean;
}) {
  return (
    <SavedViewSelector
      key={savedViews.session}
      railTrigger={rail}
      readState={savedViews.readState}
      views={savedViews.views}
      activeId={savedViews.activeId}
      modified={savedViews.modified}
      onSelect={savedViews.apply}
      onCreate={savedViews.draft.start}
      onUpdate={savedViews.update}
      onRename={savedViews.rename}
      onDuplicate={savedViews.duplicate}
      onDelete={savedViews.remove}
      align="start"
      triggerClassName={
        rail
          ? "h-10 w-10 max-w-none justify-center p-0 text-muted-foreground hover:text-foreground"
          : "h-8 w-full max-w-none justify-start px-3 text-sm"
      }
      triggerVariant="ghost"
    />
  );
}

/** What the saved views ask for: the name of a new one, or where an old one looks. */
export function LibrarySavedViewDialogs({ savedViews }: { savedViews: LibrarySavedViews }) {
  return (
    <>
      <SaveLibraryViewDialog draft={savedViews.draft} />
      <SavedViewChoiceDialog choice={savedViews.choice} />
    </>
  );
}

function SaveLibraryViewDialog({ draft }: { draft: LibrarySavedViews["draft"] }) {
  const nameInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (draft.open) nameInput.current?.focus();
  }, [draft.open]);
  return (
    <Modal
      open={draft.open}
      onClose={() => {
        if (!draft.busy) draft.close();
      }}
      title={uiText("Save current view")}
      className="max-w-md"
    >
      <form
        className="space-y-4"
        onSubmit={(event) => {
          event.preventDefault();
          void draft.save();
        }}
      >
        <label className="field-label">
          <span>{uiText("View name")}</span>
          <Input
            ref={nameInput}
            value={draft.name}
            onChange={(event) => draft.rename(event.target.value)}
            maxLength={128}
            placeholder={uiText("Ready to print")}
          />
        </label>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={draft.close} disabled={draft.busy}>
            {uiText("Cancel")}
          </Button>
          <Button type="submit" loading={draft.busy} disabled={!draft.name.trim()}>
            {uiText("Save view")}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
