import {
  LIBRARY_VIEW_LABELS,
  LIBRARY_VIEWS,
  libraryViewMode,
  type LibraryViewMode,
} from "@/features/library/url";
import { useI18n } from "@/lib/i18n";

/** Which entries the Library lists: every Model and set, each set once, or sets alone. */
export function LibraryViewSelect({
  view,
  onChange,
}: {
  view: LibraryViewMode;
  onChange: (view: LibraryViewMode) => void;
}) {
  const { t } = useI18n();
  return (
    <select
      aria-label={t("libraryView.title")}
      className="library-toolbar-view h-8 w-48 max-w-full px-2 text-xs text-foreground"
      value={view}
      onChange={(event) => onChange(libraryViewMode(event.target.value))}
    >
      {LIBRARY_VIEWS.map((option) => (
        <option key={option} value={option}>
          {t(LIBRARY_VIEW_LABELS[option])}
        </option>
      ))}
    </select>
  );
}
