import { FoldVertical, UnfoldVertical } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { LibraryViewMode } from "@/features/library/url";
import { useI18n } from "@/lib/i18n";

/** Folds each multipart set over its Models, in the tree and in the grid. */
export function CollapseSetsToggle({
  view,
  onChange,
}: {
  view: LibraryViewMode;
  onChange: (view: LibraryViewMode) => void;
}) {
  const { t } = useI18n();
  const collapsed = view === "grouped";
  const Icon = collapsed ? UnfoldVertical : FoldVertical;
  return (
    <Button
      variant="ghost"
      size="icon"
      className="h-7 w-7 aria-pressed:bg-accent aria-pressed:text-accent-foreground"
      aria-label={t("libraryView.collapseSets")}
      title={t(collapsed ? "libraryView.expandSets" : "libraryView.collapseSets")}
      aria-pressed={collapsed}
      onClick={() => onChange(collapsed ? "all" : "grouped")}
    >
      <Icon className="h-4 w-4" strokeWidth={1.6} aria-hidden />
    </Button>
  );
}
