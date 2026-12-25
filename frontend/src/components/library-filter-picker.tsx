import { useRef, useState } from "react";
import { Check, Search, X } from "lucide-react";
import { PendingFilterResults } from "@/components/library-filter-pending";
import { filterResults } from "@/components/library-filter-results-loader";
import type { LibraryFilterSource } from "@/components/library-filter-results";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { LibraryFilterCategory } from "@/components/library-filter-categories";
import { useI18n } from "@/lib/i18n";
import { useOnDemand } from "@/lib/lazy-component";
import { useMediaQuery } from "@/lib/use-media-query";

/**
 * One searchable picker; URL-owned selections update results without a draft or
 * Apply step. The frame opens at once and owns focus and the search text, so
 * typing can start before the results' code arrives.
 */
export function LibraryFilterPicker({
  inDrawer = false,
  activeCount,
  loading,
  error,
  onRetry,
  onReset,
  onClose,
  ...source
}: LibraryFilterSource & {
  inDrawer?: boolean;
  activeCount: number;
  loading: boolean;
  error: boolean;
  onRetry: () => void;
  onReset: () => void;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const code = useOnDemand(filterResults);
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState<LibraryFilterCategory | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const results = useRef<HTMLDivElement>(null);
  const touch = useMediaQuery("(pointer: coarse)");
  // Keep the choices visible until a touch user actually requests the keyboard.
  const focusTarget = touch ? closeButton : input;
  function choose(id: LibraryFilterCategory | null) {
    setCategory(id);
    setQuery("");
    results.current?.scrollTo({ top: 0 });
    focusTarget.current?.focus({ preventScroll: true });
  }
  return (
    <div id="library-filter-panel" className="flex min-h-0 flex-col">
      <div className="flex shrink-0 items-center gap-2 border-b border-border px-3 py-2.5">
        {code.status === "ready" && category ? (
          <code.module.LibraryFilterCategoryHeading
            category={category}
            filters={source.filters}
            onChange={source.onChange}
            onBack={() => choose(null)}
          />
        ) : (
          <span className="flex-1 text-sm font-medium">{t("Filters")}</span>
        )}
        <Button
          ref={closeButton}
          autoFocus={!inDrawer && touch}
          variant="ghost"
          size="icon-sm"
          aria-label={t("Close")}
          onClick={onClose}
        >
          <X className="h-4 w-4" aria-hidden />
        </Button>
      </div>
      <div className="relative mx-3 my-2 shrink-0">
        <Search
          className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"
          aria-hidden
        />
        <Input
          ref={input}
          autoFocus={!inDrawer && !touch}
          data-autofocus={inDrawer && !touch ? "" : undefined}
          type="search"
          aria-label={t("library.filters.search")}
          placeholder={t("library.filters.search")}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          className="h-9 pl-8 text-sm"
        />
      </div>
      <div ref={results} className="min-h-0 max-h-[45dvh] overflow-y-auto px-1.5 pb-2">
        {code.status === "ready" ? (
          <code.module.LibraryFilterResults
            {...source}
            category={category}
            query={query}
            valuesLoaded={!loading && !error}
            scrollRef={results}
            onChoose={choose}
          />
        ) : code.status === "pending" ? (
          <PendingFilterResults facets={source.facets} canViewPrinters={source.canViewPrinters} />
        ) : (
          <div role="alert" className="px-3 py-5 text-sm">
            <p className="mb-2">{t("Filter values could not be loaded.")}</p>
            <Button variant="outline" size="xs" onClick={() => window.location.reload()}>
              {t("Reload page")}
            </Button>
          </div>
        )}
      </div>
      {loading && (
        <p role="status" className="shrink-0 px-3 py-2 text-sm text-muted-foreground">
          {t("Loading filter values…")}
        </p>
      )}
      {error && code.status !== "failed" && (
        <div role="alert" className="shrink-0 px-3 py-2 text-sm">
          <p>{t("Filter values could not be loaded.")}</p>
          <Button variant="outline" size="xs" onClick={onRetry}>
            {t("Retry")}
          </Button>
        </div>
      )}
      <div className="flex shrink-0 items-center gap-2 border-t border-border px-3 py-2">
        <Check className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden />
        <span className="flex-1 text-xs text-muted-foreground">{t("library.filters.instant")}</span>
        <Button
          variant="ghost"
          size="xs"
          disabled={activeCount === 0}
          onClick={() => {
            onReset();
            focusTarget.current?.focus({ preventScroll: true });
          }}
        >
          {t("Reset filters")}
        </Button>
      </div>
    </div>
  );
}
