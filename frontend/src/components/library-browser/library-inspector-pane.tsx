import { LibraryInspectorToggle } from "@/components/library-inspector-toggle";
import { LibraryModelInspector } from "@/components/library-model-inspector";
import { LIBRARY_INSPECTOR_MIN_WIDTH } from "@/components/use-inspector-motion";
import type { LibraryInspection } from "./use-library-inspection";
import type { LibraryResult } from "./use-library-result";
import type { LibrarySurface } from "./use-library-surface";

/** The details pane beside the grid and the control that opens it. */
export function LibraryInspectorPane({
  inspection,
  result: { entry, snapshot, listing, authority },
  reading,
  canWrite,
}: {
  inspection: LibraryInspection;
  result: LibraryResult;
  reading: LibrarySurface["reading"];
  canWrite: boolean;
}) {
  const { available, open, coversGrid, intent, dock, moving } = inspection;
  if (!available) return null;
  return (
    <>
      <LibraryInspectorToggle
        open={open}
        coversGrid={coversGrid}
        onToggle={inspection.toggleInspector}
      />
      {intent && (
        <LibraryModelInspector
          key={entry.session}
          id={intent.id}
          open={open}
          coversGrid={coversGrid}
          focusOnOpen={intent.focusTarget === "details"}
          motionLocked={moving}
          summary={listing.models.find((model) => model.id === intent.id)}
          style={inspection.dockStyle}
          onMotionSettled={inspection.settleMotion}
          resize={
            dock && dock.maxWidth >= LIBRARY_INSPECTOR_MIN_WIDTH
              ? {
                  current: dock.width,
                  max: dock.maxWidth,
                  locked: moving,
                  onResize: inspection.chooseWidth,
                }
              : null
          }
          origin={snapshot?.entry}
          canWrite={canWrite && !authority.authorizationChanged && open}
          onOpenPage={() => reading.rememberAnchor(`/models/${intent.id}`)}
          onClose={inspection.closeInspector}
        />
      )}
    </>
  );
}
