import { Input } from "@/components/ui/input";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { FILTER_INPUT } from "@/lib/filter-input";
import { historyKeys } from "@/lib/search-filters";
import type { SavedViewFilters } from "@/types";

export function PrintHistoryFields({
  value,
  onChange,
  compact = false,
  datePicker = false,
  layout = "default",
}: {
  /** The filters panel's narrow column: one field per row, the panel's dense inputs. */
  compact?: boolean;
  /** Library dropdowns select dates; search can still edit precise timestamps. */
  datePicker?: boolean;
  layout?: "default" | "inline";
  value: Pick<SavedViewFilters, (typeof historyKeys)[number]>;
  onChange: (key: (typeof historyKeys)[number], value: string) => void;
}) {
  useUiLocale();
  const t = uiText;
  return (
    <div
      className={
        layout === "inline"
          ? "grid grid-cols-2 gap-2 xl:grid-cols-4"
          : compact
            ? "grid gap-2 py-1"
            : "grid gap-3 sm:grid-cols-2"
      }
    >
      {historyKeys.map((key) => (
        <label key={key} className="field-label min-w-0">
          <span>
            {t(`aiSearch.filter.${key}`)}
            {key.includes("duration") && ` (${t("aiSearch.seconds")})`}
          </span>
          <Input
            type={key.includes("duration") ? "number" : datePicker ? "date" : "text"}
            min={key.includes("duration") ? (key === "print_duration_max_s" ? 1 : 0) : undefined}
            max={key.includes("duration") ? 2147483647 : undefined}
            step={1}
            placeholder={
              key.includes("duration") ? t("aiSearch.seconds") : t("aiSearch.dateExample")
            }
            className={compact || layout === "inline" ? FILTER_INPUT : undefined}
            value={
              datePicker && !key.includes("duration")
                ? String(value[key] ?? "").slice(0, 10)
                : (value[key] ?? "")
            }
            title={datePicker && !key.includes("duration") ? String(value[key] ?? "") : undefined}
            onChange={(event) => onChange(key, event.target.value)}
          />
        </label>
      ))}
    </div>
  );
}
