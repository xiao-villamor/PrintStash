import { useId, useRef } from "react";
import { Loader2, TriangleAlert } from "lucide-react";
import { LibraryItems } from "@/components/library-items";
import { ModelCard } from "@/components/model-card";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { Printer3D } from "@/components/ui/printer-3d";
import { useCardComposer } from "@/components/use-card-composer";
import type { PrintableRead } from "@/features/library/printable";
import {
  checkReasons,
  nothingPrintable,
  printableFacts,
  printableRevision,
} from "@/features/library/printable-text";
import type { LibraryReadingRenderer } from "@/features/library/reading-position";
import { userMessage } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import type { PrintableModel } from "@/types/printable";
import { ModelGridSkeleton } from "./library-skeletons";
import type { LibraryInspection } from "./use-library-inspection";
import type { LibraryModelCards } from "./use-library-model-cards";
import type { LibraryReady } from "./use-library-ready";
import type { LibrarySurface } from "./use-library-surface";

export interface ReadyResultsProps {
  reads: LibraryReady;
  surface: LibrarySurface;
  inspection: LibraryInspection;
  cards: LibraryModelCards;
  onShowAll: () => void;
}

/** What can start now, then what needs a look first; or why there is nothing. */
export function ReadyResults({
  reads: { ready, check, sections },
  surface,
  inspection,
  cards,
  onShowAll,
}: ReadyResultsProps) {
  const { t } = useI18n();
  const composer = useCardComposer();
  const failed = ready.query.isError ? ready.query : check.query.isError ? check.query : null;
  const found = sections.ready.length + sections.check.length;
  const more = ready.query.hasNextPage || check.query.hasNextPage;
  if (failed && found === 0)
    return (
      <ErrorState
        className="mx-4 mt-4 sm:mx-6"
        message={userMessage(failed.error)}
        retryLabel={t("Retry")}
        retrying={failed.isFetching}
        onRetry={() => void failed.refetch()}
      />
    );
  if (ready.query.isPending || (found === 0 && check.query.isPending))
    return <ModelGridSkeleton compact={surface.compact} />;
  const reason = nothingPrintable(ready.last?.nothing);
  if (found === 0 && !more)
    return (
      <EmptyState
        icon={Printer3D}
        title={reason}
        action={
          <Button type="button" variant="outline" size="xs" onClick={onShowAll}>
            {t("ready.showAll")}
          </Button>
        }
        className="flex-1 py-20"
      />
    );
  const section = { surface, inspection, cards, composer };
  return (
    <div
      aria-busy={ready.query.isPlaceholderData || undefined}
      className={surface.compact ? "grid gap-6 p-3" : "grid gap-6 px-4 pb-6 pt-3 sm:px-6"}
    >
      {failed && (
        <ErrorState
          message={userMessage(failed.error)}
          retryLabel={t("Retry")}
          retrying={failed.isFetching}
          onRetry={() => void failed.refetch()}
        />
      )}
      {ready.last?.filament_amounts === "unavailable" && (
        <p role="status" className="text-sm text-muted-foreground">
          {t("ready.amountsUnavailable")}
        </p>
      )}
      <ReadySection
        {...section}
        id="ready"
        title={t("ready.title")}
        items={sections.ready}
        read={ready}
        empty={reason}
        docks={sections.ready.length > 0}
      />
      {(sections.check.length > 0 || check.query.hasNextPage) && (
        <ReadySection
          {...section}
          id="check"
          title={t("ready.checkFirst")}
          items={sections.check}
          read={check}
          empty={null}
          docks={sections.ready.length === 0}
        />
      )}
      {composer.dialog}
    </div>
  );
}

function ReadySection({
  id,
  title,
  items,
  read: { query },
  empty,
  docks,
  surface: { content, compact },
  inspection,
  cards,
  composer,
}: {
  id: "ready" | "check";
  title: string;
  items: PrintableModel[];
  read: PrintableRead;
  empty: string | null;
  docks: boolean;
  surface: LibrarySurface;
  inspection: LibraryInspection;
  cards: LibraryModelCards;
  composer: ReturnType<typeof useCardComposer>;
}) {
  const { t } = useI18n();
  const heading = useId();
  const renderers = useRef(new Map<string, LibraryReadingRenderer>());
  return (
    <section aria-labelledby={heading} className="min-w-0">
      <h3 id={heading} className="mb-3 text-sm font-semibold text-foreground">
        {title}
      </h3>
      {items.length === 0 && empty && <p className="text-sm text-muted-foreground">{empty}</p>}
      {items.length > 0 && (
        <LibraryItems
          items={items}
          itemKey={(item) => `/models/${item.model.id}`}
          renderItem={(item) => (
            <ModelCard
              {...cards.model(item.model)}
              draggable={false}
              onToggleSelect={undefined}
              footer={<PrintableFooter item={item} composer={composer} />}
            />
          )}
          scrollRef={content}
          readingRenderers={renderers}
          readingId={id}
          layout="grid"
          freezeInspectorTracks={inspection.open}
          onInspectorDockChange={docks ? inspection.receiveDock : undefined}
          preferredInspectorWidth={inspection.preferredWidth}
          estimateSize={compact ? 290 : 250}
          compact={compact}
        />
      )}
      {query.hasNextPage && (
        <div className="mt-4 flex justify-center">
          <Button
            type="button"
            variant="outline"
            size="sm"
            loading={query.isFetchingNextPage}
            onClick={() => void query.fetchNextPage({ cancelRefetch: false })}
          >
            {t("Show more")}
          </Button>
        </div>
      )}
    </section>
  );
}

function PrintableFooter({
  item,
  composer,
}: {
  item: PrintableModel;
  composer: ReturnType<typeof useCardComposer>;
}) {
  const { t } = useI18n();
  const facts = printableFacts(item);
  const revision = printableRevision(item);
  const reasons = checkReasons(item);
  const preparing = composer.preparing && composer.target?.model.id === item.model.id;
  return (
    <div className="library-card-summary-container">
      <div className="flex min-w-0 flex-col gap-1">
        <div className="flex min-h-7 items-center justify-between gap-2">
          <span title={item.filename} className="min-w-0 truncate text-xs text-muted-foreground">
            {revision}
          </span>
          <Button
            type="button"
            variant="outline"
            size="xs"
            className="shrink-0"
            aria-busy={preparing || undefined}
            aria-label={t("ready.printOn", { model: item.model.name, printer: item.printer_name })}
            onClick={() =>
              void composer.prepare({
                model: item.model,
                fileId: item.file_id,
                plate: item.plate_index,
                printerId: item.printer_id,
              })
            }
          >
            {preparing ? (
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
            ) : (
              <Printer3D className="h-4 w-4" aria-hidden />
            )}
            {t("Print")}
          </Button>
        </div>
        <p
          title={[facts.printer, facts.amounts].filter(Boolean).join(" · ")}
          className="flex min-w-0 text-sm"
        >
          <span className="truncate">{facts.printer}</span>
          {facts.amounts && (
            <span className="shrink-0 whitespace-pre tabular-nums"> · {facts.amounts}</span>
          )}
        </p>
        {reasons && (
          <p title={reasons} className="flex min-w-0 items-center gap-1.5 text-sm">
            <TriangleAlert className="size-4 shrink-0 text-warning" aria-hidden />
            <span className="truncate">{reasons}</span>
          </p>
        )}
      </div>
    </div>
  );
}
