import { Suspense } from "react";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { Skeleton } from "@/components/ui/skeleton";
import type { SavedViewChoice } from "@/features/library/saved-view-choice";
import { useUiLocale } from "@/lib/i18n";
import { lazyImport } from "@/lib/lazy-component";
import { uiText } from "@/lib/locale";

const CollectionPicker = lazyImport(() =>
  import("@/components/collection-picker").then((module) => ({ default: module.CollectionPicker })),
);

/** Asks which collection a saved view means before it opens or copies one. */
export function SavedViewChoiceDialog({ choice }: { choice: SavedViewChoice }) {
  useUiLocale();
  const { view, busy } = choice;
  function close() {
    if (!busy) choice.cancel();
  }
  return (
    <Modal
      open={view !== null}
      onClose={close}
      title={uiText("savedView.chooseTitle")}
      className="max-w-md"
      footer={
        <Button type="button" variant="outline" onClick={close} disabled={busy}>
          {uiText("Cancel")}
        </Button>
      }
    >
      {view && (
        <div className="space-y-4" aria-busy={busy}>
          <p className="text-sm wrap-anywhere">
            {view.destination === "unconfirmed"
              ? uiText("savedView.chooseUnconfirmed", {
                  value1: view.name,
                  value2: view.filters.collection ?? "",
                })
              : uiText("savedView.chooseUnavailable", { value1: view.name })}
          </p>
          <fieldset disabled={busy} className="rounded-md border border-border">
            <Suspense fallback={<Skeleton aria-busy="true" className="h-32 w-full" />}>
              <CollectionPicker
                minRole="view"
                selectedPath={null}
                noneLabel={uiText("savedView.wholeLibrary")}
                emptyLabel={uiText("savedView.noCollections")}
                onSelect={(collection) => void choice.choose(collection)}
              />
            </Suspense>
          </fieldset>
        </div>
      )}
    </Modal>
  );
}
