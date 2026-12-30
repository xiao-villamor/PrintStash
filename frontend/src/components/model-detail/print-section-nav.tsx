import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

import { modelDetailSectionLabel } from "./presentation";

const PRINT_DETAIL_SECTIONS = ["revisions", "settings", "costing"] as const;
type PrintDetailSection = (typeof PRINT_DETAIL_SECTIONS)[number];

/** The Print tab's sections, underlined on their own rule below the page tabs. */
export function PrintSectionNav({
  active,
  onOpen,
}: {
  active: string;
  onOpen: (section: PrintDetailSection) => void;
}) {
  return (
    <nav
      aria-label={uiText("modelDetail.printSections")}
      className="-mx-2 -mb-px flex flex-wrap gap-1"
    >
      {PRINT_DETAIL_SECTIONS.map((section) => {
        const current = section === active;
        return (
          <button
            key={section}
            type="button"
            aria-current={current ? "page" : undefined}
            onClick={() => onOpen(section)}
            className={cn(
              "group relative inline-flex h-11 items-center whitespace-nowrap text-sm font-medium transition-[color] duration-press hover:text-foreground focus-visible:outline-none",
              current ? "text-foreground" : "text-muted-foreground",
            )}
          >
            <span className="rounded-md px-2 py-1 transition-[background-color] duration-press group-hover:bg-muted group-focus-visible:ring-2 group-focus-visible:ring-ring">
              {section === "revisions" ? uiText("Revisions") : modelDetailSectionLabel(section)}
            </span>
            {current && (
              <span aria-hidden className="absolute inset-x-2 bottom-0 h-0.5 bg-foreground" />
            )}
          </button>
        );
      })}
    </nav>
  );
}
