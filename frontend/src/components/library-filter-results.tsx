import type { RefObject } from "react";
import {
  ArrowLeft,
  BadgeCheck,
  Calendar,
  Check,
  ChevronRight,
  Copy,
  Cpu,
  FileBox,
  GitBranch,
  HardDrive,
  History,
  Layers,
  Palette,
  Star,
  Tags,
  type LucideIcon,
} from "lucide-react";
import { LibraryReadyFilter } from "@/components/library-browser/library-ready-filter";
import type { ReadyFilter } from "@/types/ready-filter";
import { Printer3D } from "@/components/ui/printer-3d";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import {
  LibraryFilterChoiceList,
  type FilterChoice,
} from "@/components/library-filter-choice-list";
import { FILTER_LAYOUT } from "@/components/library-filter-layout";
import { PrintHistoryFields } from "@/components/print-history-fields";
import {
  categoryCount,
  categoryLabel,
  clearCategory,
  type ChangeLibraryFilter,
  type LibraryFilterCategory,
} from "@/components/library-filter-categories";
import { FILTER_SECTIONS, QUICK_FILTERS } from "@/features/library/filter-sections";
import { filterValueText } from "@/lib/filter-labels";
import { searchText } from "@/lib/search-text";
import { useI18n } from "@/lib/i18n";
import type { ModelFacetsRead, PrinterRead, SavedViewFilters, TagRead } from "@/types";

type FilterGroup = { id: LibraryFilterCategory; label: string; choices: FilterChoice[] };
type Translate = ReturnType<typeof useI18n>["t"];
export interface LibraryFilterSource {
  filters: SavedViewFilters;
  facets?: ModelFacetsRead;
  tags: TagRead[];
  printers: PrinterRead[];
  canViewPrinters: boolean;
  onChange: ChangeLibraryFilter;
  onReadyChange?: (value: ReadyFilter | null) => void;
}

const ICONS = {
  material_type: Palette,
  file_type: FileBox,
  revision_status: GitBranch,
  printed: Check,
  slicer_name: Layers,
  printer_model: Cpu,
  print_outcome: BadgeCheck,
  storage: HardDrive,
  has_similar_candidates: Copy,
  tags: Tags,
  printer: Printer3D,
  favorites: Star,
  uploaded: Calendar,
  history: History,
} as const satisfies Record<LibraryFilterCategory, LucideIcon>;
const facetsOrder: (keyof ModelFacetsRead)[] = [
  "material_type",
  "file_type",
  "revision_status",
  "printed",
  "slicer_name",
  "printer_model",
  "print_outcome",
  "storage",
];

function filterGroups(
  { filters, facets, tags, printers, canViewPrinters, onChange }: LibraryFilterSource,
  t: Translate,
): FilterGroup[] {
  const groups: FilterGroup[] = facetsOrder.map((key) => {
    const selected =
      key === "printed"
        ? filters.printed == null
          ? []
          : [filters.printed ? "yes" : "no"]
        : (filters[key] ?? []);
    const values = facets?.[key] ?? [];
    const options = [
      ...values,
      ...selected
        .filter((value) => !values.some((item) => item.value === value))
        .map((value) => ({ value, count: undefined })),
    ];
    return {
      id: key,
      label: categoryLabel(key),
      choices: options.map((item) => ({
        ...item,
        label:
          key === "printed"
            ? t(item.value === "yes" ? "Printed" : "Not printed")
            : filterValueText(key, item.value),
        checked: selected.includes(item.value),
        select: (checked) =>
          onChange(
            key,
            key === "printed"
              ? checked
                ? [item.value]
                : []
              : checked
                ? [...selected, item.value]
                : selected.filter((value) => value !== item.value),
          ),
      })),
    };
  });
  groups.push({
    id: "tags",
    label: categoryLabel("tags"),
    choices: [
      ...tags.map((tag) => ({
        value: tag.slug,
        label: tag.name,
        count: tag.model_count + (tag.multipart_model_count ?? 0),
      })),
      ...filters.tag
        .filter((slug) => !tags.some((tag) => tag.slug === slug))
        .map((slug) => ({ value: slug, label: slug, count: undefined })),
    ].map((tag) => ({
      ...tag,
      checked: filters.tag.includes(tag.value),
      select: (checked) =>
        onChange(
          "tag",
          checked
            ? [...filters.tag, tag.value]
            : filters.tag.filter((value) => value !== tag.value),
        ),
    })),
  });
  if (canViewPrinters)
    groups.push({
      id: "printer",
      label: categoryLabel("printer"),
      choices: [
        {
          value: "any",
          label: t("On a printer"),
          checked: filters.printer_presence === "any",
          select: (checked) => onChange("printer_presence", checked ? ["any"] : []),
        },
        {
          value: "none",
          label: t("Not on a printer"),
          checked: filters.printer_presence === "none",
          select: (checked) => onChange("printer_presence", checked ? ["none"] : []),
        },
        ...printers.map((printer) => ({
          value: String(printer.id),
          label: printer.name,
          checked: filters.printer_id === printer.id,
          select: (checked: boolean) => onChange("printer_id", checked ? [String(printer.id)] : []),
        })),
      ],
    });
  groups.push(
    {
      id: "favorites",
      label: categoryLabel("favorites"),
      choices: [
        {
          value: "true",
          label: t("Favorites"),
          checked: filters.favorites,
          select: (checked) => onChange("favorites", checked ? ["true"] : []),
        },
      ],
    },
    {
      id: "has_similar_candidates",
      label: categoryLabel("has_similar_candidates"),
      choices: ([true, false] as const).map((value) => ({
        value: value ? "yes" : "no",
        label: t(value ? "Yes" : "No"),
        checked: filters.has_similar_candidates === value,
        select: (checked) =>
          onChange("has_similar_candidates", checked ? [value ? "yes" : "no"] : []),
      })),
    },
    { id: "uploaded", label: categoryLabel("uploaded"), choices: [] },
    { id: "history", label: categoryLabel("history"), choices: [] },
  );
  return groups;
}

function categorySummary(group: FilterGroup, filters: SavedViewFilters, t: Translate) {
  if (group.id === "uploaded") {
    const { uploaded_after: after, uploaded_before: before } = filters;
    if (after && before) return `${after} – ${before}`;
    if (after) return `${t("After")} ${after}`;
    if (before) return `${t("Before")} ${before}`;
    return null;
  }
  if (group.id === "history") {
    const active = categoryCount("history", filters);
    return active ? t("library.filters.conditions", { count: active }) : null;
  }
  const labels = group.choices.filter((choice) => choice.checked).map((choice) => choice.label);
  return labels.length ? labels.join(", ") : null;
}

function CategoryRow({
  group,
  filters,
  onChoose,
}: {
  group: FilterGroup;
  filters: SavedViewFilters;
  onChoose: (id: LibraryFilterCategory) => void;
}) {
  const { t } = useI18n();
  const Icon = ICONS[group.id];
  const active = categoryCount(group.id, filters);
  const selected = categorySummary(group, filters, t);
  return (
    <button
      type="button"
      onClick={() => onChoose(group.id)}
      aria-label={selected ? `${group.label}: ${selected}` : group.label}
      data-active={active > 0 || undefined}
      className="group/filter flex min-h-9 w-full items-center gap-2.5 rounded px-2 py-1.5 text-left text-sm transition-colors duration-press hover:bg-popover-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
    >
      <span
        className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-sm ${active ? "bg-accent text-accent-foreground" : "bg-muted text-muted-foreground"}`}
      >
        <Icon className="h-4 w-4" aria-hidden />
      </span>
      <span className="shrink-0">{group.label}</span>
      <span className="min-w-0 flex-1 truncate text-right text-xs text-muted-foreground">
        {selected}
      </span>
      {active > 1 && (
        <span
          aria-hidden
          className="shrink-0 rounded-sm bg-accent px-1 text-xs tabular-nums text-accent-foreground"
        >
          {active}
        </span>
      )}
      <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
    </button>
  );
}

function QuickFilterRow({
  group,
  filters,
  onChange,
}: Pick<LibraryFilterSource, "filters" | "onChange"> & { group: FilterGroup }) {
  const { t } = useI18n();
  const Icon = ICONS[group.id];
  const label = (
    <>
      <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-sm bg-muted text-muted-foreground">
        <Icon className="h-4 w-4" aria-hidden />
      </span>
      <span className={FILTER_LAYOUT.quickLabel}>{group.label}</span>
    </>
  );
  if (group.id === "favorites") {
    const choice = group.choices[0]!;
    return (
      <div className="flex min-h-9 items-center gap-2.5 px-2 py-1 text-sm">
        {label}
        <Switch
          checked={choice.checked}
          onChange={choice.select}
          label={group.label}
          stateLabels={null}
        />
      </div>
    );
  }
  return (
    <div className={FILTER_LAYOUT.quickRow}>
      {label}
      <div role="group" aria-label={group.label} className={FILTER_LAYOUT.quickChoices}>
        {[null, ...group.choices].map((choice) => {
          const pressed = choice ? choice.checked : !group.choices.some((item) => item.checked);
          return (
            <button
              key={choice?.value ?? "any"}
              type="button"
              aria-pressed={pressed}
              onClick={() => {
                if (choice) choice.select(true);
                else clearCategory(group.id, filters, onChange);
              }}
              className={`${FILTER_LAYOUT.quickChoice} transition-colors duration-press focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring ${pressed ? "bg-accent text-accent-foreground" : "text-muted-foreground hover:bg-popover-hover hover:text-foreground"}`}
            >
              {choice?.label ?? t("library.filters.any")}
            </button>
          );
        })}
      </div>
    </div>
  );
}

/** The panel's title inside a category, with the way back and that category's own Clear. */
export function LibraryFilterCategoryHeading({
  category,
  filters,
  onChange,
  onBack,
}: Pick<LibraryFilterSource, "filters" | "onChange"> & {
  category: LibraryFilterCategory;
  onBack: () => void;
}) {
  const { t } = useI18n();
  return (
    <>
      <Button variant="ghost" size="icon-sm" aria-label={t("Back")} onClick={onBack}>
        <ArrowLeft className="h-4 w-4" aria-hidden />
      </Button>
      <span className="flex-1 text-sm font-medium">{categoryLabel(category)}</span>
      {categoryCount(category, filters) > 0 && (
        <Button
          variant="ghost"
          size="xs"
          onClick={() => clearCategory(category, filters, onChange)}
        >
          {t("Clear")}
        </Button>
      )}
    </>
  );
}

/** Every category, or the values that match one category and the search. */
export function LibraryFilterResults({
  category,
  query,
  valuesLoaded,
  scrollRef,
  onChoose,
  ...source
}: LibraryFilterSource & {
  category: LibraryFilterCategory | null;
  query: string;
  valuesLoaded: boolean;
  scrollRef: RefObject<HTMLElement | null>;
  onChoose: (id: LibraryFilterCategory) => void;
}) {
  const { t } = useI18n();
  const { filters, onChange } = source;
  const needle = searchText(query);
  const matches = (label: string) => searchText(label).includes(needle);
  const ready =
    !category && source.onReadyChange && matches(t("ready.title")) ? (
      <LibraryReadyFilter value={filters.ready ?? null} onChange={source.onReadyChange} />
    ) : null;
  const groups = filterGroups(source, t);
  const visible = groups.flatMap((group) => {
    if (category && category !== group.id) return [];
    const choices = group.choices.filter((choice) => matches(group.label) || matches(choice.label));
    return !needle || matches(group.label) || choices.length ? [{ ...group, choices }] : [];
  });
  return (
    <>
      {needle && ready}
      {!ready && visible.length === 0 && (
        <p role="status" className="px-3 py-5 text-sm text-muted-foreground">
          {t("library.filters.noMatches")}
        </p>
      )}
      {!category && !needle && (
        <>
          <section
            aria-label={t("library.filters.sectionQuick")}
            className={FILTER_LAYOUT.quickSection}
          >
            <h3 className={FILTER_LAYOUT.heading}>{t("library.filters.sectionQuick")}</h3>
            {ready}
            {QUICK_FILTERS.map((id) => {
              const group = groups.find((item) => item.id === id);
              return group ? (
                <QuickFilterRow key={id} group={group} filters={filters} onChange={onChange} />
              ) : null;
            })}
          </section>
          {FILTER_SECTIONS.map((section) => (
            <section
              key={section.label}
              aria-label={t(section.label)}
              className={FILTER_LAYOUT.section}
            >
              <h3 className={FILTER_LAYOUT.heading}>{t(section.label)}</h3>
              {section.ids.map((id) => {
                const group = groups.find((item) => item.id === id);
                return group ? (
                  <CategoryRow key={id} group={group} filters={filters} onChoose={onChoose} />
                ) : null;
              })}
            </section>
          ))}
        </>
      )}
      {(category !== null || needle.length > 0) &&
        visible.map((group) => {
          return (
            <section key={group.id} aria-label={group.label} className="px-1 py-1">
              {!category && (
                <h3 className="px-2 py-1.5 text-xs font-medium text-muted-foreground">
                  {group.label}
                </h3>
              )}
              {group.id === "uploaded" ? (
                <div className="grid grid-cols-2 gap-2 px-2 py-2">
                  {(["uploaded_after", "uploaded_before"] as const).map((key) => (
                    <label key={key} className="field-label">
                      {t(key === "uploaded_after" ? "After" : "Before")}
                      <Input
                        type="date"
                        value={filters[key] ?? ""}
                        onChange={(event) =>
                          onChange(key, event.target.value ? [event.target.value] : [])
                        }
                      />
                    </label>
                  ))}
                </div>
              ) : group.id === "history" ? (
                <div className="px-2">
                  <PrintHistoryFields
                    compact
                    datePicker
                    value={filters}
                    onChange={(key, value) => onChange(key, value ? [value] : [])}
                  />
                </div>
              ) : group.choices.length > 0 ? (
                <LibraryFilterChoiceList choices={group.choices} scrollRef={scrollRef} />
              ) : (
                valuesLoaded && (
                  <p role="status" className="px-2 py-3 text-xs text-muted-foreground">
                    {t("library.filters.noValues")}
                  </p>
                )
              )}
            </section>
          );
        })}
    </>
  );
}
