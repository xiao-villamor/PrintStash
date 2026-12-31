import {
  structuredLibraryFilterKeys,
  structuredLibraryFilterLabel,
} from "@/features/library/filters";
import { filterValueText } from "@/lib/filter-labels";
import type { useI18n } from "@/lib/i18n";
import { translateUiText, uiText } from "@/lib/locale";
import { hoursOfLimit } from "@/features/library/ready-filter";
import { formatNumber } from "@/lib/format";
import { historyKeys } from "@/lib/search-filters";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryCatalogs } from "./use-library-filter-options";

export interface ActiveFilter {
  label: string;
  onRemove: () => void;
}

/** Every filter in the URL, named as its control names it, with the edit that drops it. */
export function activeLibraryFilters(
  address: LibraryAddress,
  { tags, printers }: LibraryCatalogs,
  locale: ReturnType<typeof useI18n>["locale"],
): ActiveFilter[] {
  const ui = (value: string) => translateUiText(locale, value);
  const { filters, structured, searchParams } = address;
  const query = address.query.trim();
  const items: ActiveFilter[] = [];
  if (address.favorites)
    items.push({ label: uiText("Favorites"), onRemove: address.toggleFavorites });
  if (address.view === "multipart" && address.section === "models")
    items.push({
      label: uiText("libraryView.multipart"),
      onRemove: () => address.setView("all"),
    });
  if (address.ready) {
    const { printer_id, within_s } = address.ready;
    const printer = printers.find((item) => item.id === printer_id);
    items.push({
      label: [
        uiText("ready.title"),
        printer?.name,
        within_s === null
          ? undefined
          : uiText("ready.hours", { value1: formatNumber(hoursOfLimit(within_s)) }),
      ]
        .filter((part) => part !== undefined)
        .join(" · "),
      onRemove: () => address.setReady(null),
    });
  }
  if (query)
    items.push({
      label: `${ui("Search")}: ${query}`,
      onRemove: () => address.setParam("q", null),
    });
  for (const slug of filters.tag) {
    const tag = tags.find((item) => item.slug === slug);
    items.push({
      label: `${ui("Tag")}: ${tag?.name ?? slug}`,
      onRemove: () => address.setTags(filters.tag.filter((item) => item !== slug)),
    });
  }
  if (filters.printer_id !== null) {
    const printer = printers.find((item) => item.id === filters.printer_id);
    items.push({
      label: `${ui("Printer")}: ${printer?.name ?? filters.printer_id}`,
      onRemove: () => address.setPrinter(null),
    });
  }
  if (filters.printer_presence !== null)
    items.push({
      label:
        filters.printer_presence === "none" ? uiText("Not on a printer") : uiText("On a printer"),
      onRemove: () => address.setPrinterPresence(null),
    });
  for (const key of structuredLibraryFilterKeys) {
    const values = structured[key];
    for (const value of values)
      items.push({
        label: `${structuredLibraryFilterLabel(key)}: ${filterValueText(key, value)}`,
        onRemove: () =>
          address.setStructured(
            key,
            values.filter((item) => item !== value),
          ),
      });
  }
  for (const key of ["uploaded_after", "uploaded_before", ...historyKeys] as const) {
    const value = searchParams.get(key);
    if (value)
      items.push({
        label: `${key === "uploaded_after" ? ui("Uploaded after") : key === "uploaded_before" ? ui("Uploaded before") : ui(`aiSearch.filter.${key}`)}: ${value}`,
        onRemove: () => address.setParam(key, null),
      });
  }
  return items;
}
