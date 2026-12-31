import { PanelRight } from "lucide-react";
import { useLayoutEffect } from "react";
import { createPortal } from "react-dom";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { useNavigationShell } from "@/lib/navigation-shell";

/** The shell supplies a position, not a second copy of the inspector state.
 * Render only while available. The opener is the focus target on dismissal. */
export function LibraryInspectorToggle({
  open,
  coversGrid,
  onToggle,
}: {
  open: boolean;
  coversGrid: boolean;
  onToggle: (opener: HTMLButtonElement) => void;
}) {
  useUiLocale();
  const { inspectorHost } = useNavigationShell();
  // When Details covers the workspace, exclude the header from keyboard
  // navigation too. Restore it even if the whole Library unmounts.
  useLayoutEffect(() => {
    if (!coversGrid) return;
    const header = inspectorHost?.closest("header");
    if (!header || header.hasAttribute("inert")) return;
    header.setAttribute("inert", "");
    return () => header.removeAttribute("inert");
  }, [coversGrid, inspectorHost]);

  if (!inspectorHost) return null;
  return createPortal(
    <button
      type="button"
      aria-label={uiText("Show or hide details")}
      title={uiText("Show or hide details")}
      aria-controls="model-drawer"
      aria-pressed={open}
      onClick={(event) => onToggle(event.currentTarget)}
      className={`hidden h-8 w-8 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring md:inline-flex ${open ? "bg-muted text-foreground" : ""}`}
    >
      <PanelRight className="h-4 w-4" aria-hidden />
    </button>,
    inspectorHost,
  );
}
