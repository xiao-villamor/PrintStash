import { FILTER_LAYOUT } from "@/components/library-filter-layout";
import { Skeleton } from "@/components/ui/skeleton";
import { FILTER_SECTIONS, QUICK_FILTERS } from "@/features/library/filter-sections";
import { structuredLibraryFilterLabel } from "@/features/library/filters";
import { useI18n } from "@/lib/i18n";
import type { ModelFacetsRead } from "@/types";

/** The category list before its code arrives. Hidden labels wrap as they will in any language. */
export function PendingFilterResults({
  facets,
  canViewPrinters,
}: {
  facets?: ModelFacetsRead;
  canViewPrinters: boolean;
}) {
  const { t } = useI18n();
  const bar = <Skeleton className="absolute inset-x-2 inset-y-1.5" />;
  return (
    <div aria-busy="true">
      <div className={FILTER_LAYOUT.quickSection}>
        <h3 className={FILTER_LAYOUT.heading}>{t("library.filters.sectionQuick")}</h3>
        <div className="relative h-9">{bar}</div>
        {QUICK_FILTERS.map((id) => {
          if (id === "favorites")
            return (
              <div key={id} className="relative h-9">
                {bar}
              </div>
            );
          const choices =
            id === "printed"
              ? (facets?.printed ?? []).map(({ value }) =>
                  t(value === "yes" ? "Printed" : "Not printed"),
                )
              : [t("Yes"), t("No")];
          return (
            <div key={id} className={`relative ${FILTER_LAYOUT.quickRow}`}>
              {bar}
              <span className="h-6 w-6 shrink-0" />
              <span className={`invisible ${FILTER_LAYOUT.quickLabel}`}>
                {structuredLibraryFilterLabel(id)}
              </span>
              <div className={`invisible ${FILTER_LAYOUT.quickChoices}`}>
                {[t("library.filters.any"), ...choices].map((label) => (
                  <span key={label} className={FILTER_LAYOUT.quickChoice}>
                    {label}
                  </span>
                ))}
              </div>
            </div>
          );
        })}
      </div>
      {FILTER_SECTIONS.map(({ label, ids }) => (
        <div key={label} className={FILTER_LAYOUT.section}>
          <h3 className={FILTER_LAYOUT.heading}>{t(label)}</h3>
          {ids.map(
            (id) =>
              (canViewPrinters || id !== "printer") && (
                <div key={id} className="relative h-9">
                  {bar}
                </div>
              ),
          )}
        </div>
      ))}
    </div>
  );
}
