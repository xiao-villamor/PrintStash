import type { ReactNode } from "react";
import { uiText } from "@/lib/locale";
import { useFileDrop } from "./use-file-drop";
import type { LibraryUpload } from "./use-library-upload";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryInspection } from "./use-library-inspection";
import type { LibrarySurface } from "./use-library-surface";

/**
 * The scrolling area, which also receives dropped files.
 *
 * `bg-local` paints the background inside the scrolled content, so Chrome sees
 * opaque content and scrolls the grid on the compositor without giving up LCD
 * text. With the background painted behind the scroller, a display at 100% or
 * 125% scaling scrolled on the main thread: every wheel step waited for script,
 * layout and paint.
 */
export function LibraryScroller({
  surface: { content, reading, compact },
  inspection,
  section,
  upload: { canUpload, startWithDrop },
  selectionBar,
  children,
}: {
  surface: LibrarySurface;
  inspection: LibraryInspection;
  section: LibraryAddress["section"];
  upload: { canUpload: boolean; startWithDrop: LibraryUpload["startWithDrop"] };
  selectionBar: ReactNode;
  children: ReactNode;
}) {
  const drop = useFileDrop(canUpload, startWithDrop);
  const browsing = section === "models";
  return (
    <main
      ref={content}
      tabIndex={-1}
      aria-busy={reading.status === "restoring"}
      inert={inspection.coversGrid}
      data-inspector-open={inspection.open || undefined}
      data-inspector-moving={inspection.moving || undefined}
      data-inspector-grid={browsing || undefined}
      data-inspector-layout={browsing ? "grid" : undefined}
      data-inspector-compact-dock={(compact && !!inspection.dock) || undefined}
      style={inspection.dockStyle}
      className="@container/library relative flex min-w-0 flex-1 flex-col overflow-y-auto bg-background bg-local"
      {...drop.handlers}
    >
      {selectionBar}
      {drop.dragging && canUpload && (
        <div className="pointer-events-none absolute inset-0 z-floating flex items-center justify-center border-2 border-dashed border-primary bg-primary/5">
          <span className="bg-background border border-border rounded px-4 py-2 font-mono text-xs uppercase tracking-widest shadow">
            {uiText("Drop to upload")}
          </span>
        </div>
      )}
      {children}
    </main>
  );
}
