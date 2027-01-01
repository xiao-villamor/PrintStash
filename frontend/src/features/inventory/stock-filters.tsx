import { useI18n } from "@/lib/i18n";
import type { Spool } from "@/types/inventory";
import { useInventoryText } from "./text";

const fields = ["material", "vendor", "location"] as const;
type Field = (typeof fields)[number];
export type StockFilters = Partial<Record<Field, string>> & { group?: Field };

const style = "h-9 max-w-48 rounded-md border border-field-edge bg-field-surface px-2 text-sm";

export function StockControls({
  spools,
  filters,
  onChange,
}: {
  spools: readonly Spool[];
  filters: StockFilters;
  onChange: (filters: StockFilters) => void;
}) {
  const { t, locale } = useI18n();
  const text = useInventoryText();
  const labels = {
    material: t("Material"),
    vendor: t("Manufacturer"),
    location: t("materials.storageLocation"),
  };
  return (
    <div className="flex flex-wrap gap-2">
      {fields.map((field) => {
        const values = new Set(
          spools.map((spool) => spool[field]).filter((value) => value !== null),
        );
        const selected = filters[field] ?? "";
        if (selected) values.add(selected);
        if (values.size < 2 && !selected && spools.every((spool) => spool[field] !== null))
          return null;
        if (!values.size) return null;
        return (
          <select
            key={field}
            aria-label={labels[field]}
            className={style}
            value={selected}
            onChange={(event) => onChange({ ...filters, [field]: event.target.value })}
          >
            <option value="">{labels[field]}</option>
            {[...values]
              .sort((a, b) => a.localeCompare(b, locale))
              .map((value) => (
                <option key={value} value={value}>
                  {value}
                </option>
              ))}
          </select>
        );
      })}
      <select
        aria-label={text("groupBy")}
        className={style}
        value={filters.group ?? ""}
        onChange={(event) =>
          onChange({ ...filters, group: fields.find((field) => field === event.target.value) })
        }
      >
        <option value="">{text("groupBy")}</option>
        {fields.map((field) => (
          <option key={field} value={field}>
            {labels[field]}
          </option>
        ))}
      </select>
    </div>
  );
}
