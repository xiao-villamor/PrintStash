/** The models the viewer works with: the newest and the last printed, and where they left off. */
import { Box, FolderClosed } from "lucide-react";
import { useRef, useState } from "react";
import { ProtectedThumbnail } from "@/components/protected-thumbnail";
import { Skeleton } from "@/components/ui/skeleton";
import { TabBar } from "@/components/ui/tabs";
import { formatNumber, timeAgo } from "@/lib/format";
import { useI18n, type MessageKey } from "@/lib/i18n";
import { Link } from "@/lib/link";
import type { LibraryBrowseEntry } from "@/types/library-browse";
import { Note, ReadError } from "../panel";
import {
  RECENT_MODEL_LIMIT,
  useWorkshopModels,
  useWorkshopReads,
  type WorkshopModelsView,
} from "../reads";
import { useFitItems } from "../grid/use-fit-items";
import { RowLink } from "./row-link";

const MODEL_VIEWS = ["added", "printed"] as const satisfies readonly WorkshopModelsView[];
const MODEL_VIEW_LABEL = {
  added: "workshop.recentlyAdded",
  printed: "workshop.recentlyPrinted",
} satisfies Record<WorkshopModelsView, MessageKey>;

const GRID =
  "grid grid-cols-2 gap-3 px-4 pt-4 @lg/models:grid-cols-3 @3xl/models:grid-cols-4 @5xl/models:grid-cols-6";

export function RecentModelsWidget() {
  const { t } = useI18n();
  const [view, setView] = useState<WorkshopModelsView>("added");
  const models = useWorkshopModels(view);
  const loading = !models.isError && !models.isFetchedAfterMount;
  const body = useRef<HTMLDivElement>(null);
  useFitItems(body);
  // The printed order puts never-printed models last; they belong to the other list.
  const items =
    models.data?.items.filter((item) => view === "added" || lastPrinted(item) !== null) ?? [];
  return (
    <section
      aria-label={t("workshop.models")}
      className="@container/models flex h-full min-h-0 min-w-0 flex-col overflow-hidden rounded-lg border border-border bg-card"
    >
      <div className="shrink-0 border-b border-border px-4">
        <TabBar
          variant="section"
          label={t("workshop.models")}
          className="-mb-px"
          active={view}
          tabs={MODEL_VIEWS.map((key) => ({ key, label: t(MODEL_VIEW_LABEL[key]) }))}
          onChange={setView}
        />
      </div>
      <div ref={body} className="min-h-0 flex-1 overflow-hidden pb-4">
        {loading && (
          <div role="status" aria-label={t("Loading…")} className={GRID}>
            {Array.from({ length: RECENT_MODEL_LIMIT }, (_, index) => (
              <Skeleton key={index} className="aspect-[4/3]" />
            ))}
          </div>
        )}
        {models.isError && (
          <ReadError
            message={t("workshop.recentUnavailable")}
            retry={() => void models.refetch()}
          />
        )}
        {models.isSuccess &&
          !loading &&
          (items.length > 0 ? (
            <ul className={GRID}>
              {items.map((item) => (
                <ModelCard key={`${item.kind}:${modelOf(item).id}`} item={item} view={view} />
              ))}
            </ul>
          ) : (
            <Note>{t(view === "added" ? "workshop.noRecent" : "workshop.noPrinted")}</Note>
          ))}
      </div>
    </section>
  );
}

function modelOf(item: LibraryBrowseEntry) {
  return item.kind === "model" ? item.model : item.multipart;
}

function lastPrinted(item: LibraryBrowseEntry) {
  return item.kind === "model" ? (item.model.print_summary?.last_printed_at ?? null) : null;
}

/** The collection a model is filed in, without the ancestors every model shares. */
function collectionName(label: string | null | undefined) {
  return label?.split("/").at(-1) || null;
}

function ModelCard({ item, view }: { item: LibraryBrowseEntry; view: WorkshopModelsView }) {
  const { t } = useI18n();
  const model = modelOf(item);
  const printedAt = lastPrinted(item);
  const success = item.kind === "model" ? (item.model.print_summary?.success_rate ?? null) : null;
  const folder = collectionName(model.collection_label);
  return (
    <li className="min-w-0">
      <Link
        href={`/${item.kind === "model" ? "models" : "multipart-models"}/${model.id}`}
        className="group flex h-full flex-col overflow-hidden rounded-lg border border-border hover:border-ring hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <ProtectedThumbnail
          path={
            item.kind === "model" ? item.model.thumbnail_url : item.multipart.cover_thumbnail_url
          }
          alt=""
          className="relative aspect-[4/3] overflow-hidden border-b border-border bg-muted/40"
          imageClassName="size-full object-contain p-2"
          placeholder={
            <span className="grid size-full place-items-center">
              <Box aria-hidden className="size-8 text-muted-foreground" />
            </span>
          }
        />
        <span className="grid gap-1 px-3 py-2.5">
          <span className="line-clamp-2 text-sm font-medium [overflow-wrap:anywhere]">
            {model.name}
          </span>
          {view === "printed" && printedAt ? (
            <span className="grid text-xs text-muted-foreground">
              <span className="truncate">
                {t("workshop.printedAgo", { time: timeAgo(printedAt) })}
              </span>
              {success !== null && (
                <span className="truncate tabular-nums">
                  {t("workshop.successShare", {
                    rate: formatNumber(success, { style: "percent", maximumFractionDigits: 0 }),
                  })}
                </span>
              )}
            </span>
          ) : (
            folder && (
              <span
                className="truncate text-xs text-muted-foreground"
                title={model.collection_label ?? undefined}
              >
                {folder}
              </span>
            )
          )}
        </span>
      </Link>
    </li>
  );
}

/** The collection this browser last opened, one row to step back into it. */
export function ContinueWidget() {
  const { t } = useI18n();
  const { collection, collectionUnavailable, lastCollection } = useWorkshopReads();
  return (
    <section
      aria-label={t("workshop.continue")}
      className="flex h-full min-h-0 min-w-0 flex-col justify-center overflow-hidden rounded-lg border border-border bg-card"
    >
      {lastCollection && (
        <RowLink
          href={`/?${new URLSearchParams({ c: lastCollection.path, cid: String(lastCollection.id) })}`}
          title={lastCollection.name}
          caption={t("workshop.lastCollection")}
          thumbnail={<FolderClosed aria-hidden className="size-5 shrink-0 text-muted-foreground" />}
        />
      )}
      {collectionUnavailable && (
        <ReadError
          message={t("workshop.collectionUnavailable")}
          retry={() => void collection.refetch()}
        />
      )}
      {!lastCollection && !collectionUnavailable && !collection.isFetching && (
        <p className="flex items-center gap-3 px-4 text-sm text-muted-foreground">
          <FolderClosed aria-hidden className="size-5 shrink-0" />
          {t("workshop.noLastCollection")}
        </p>
      )}
    </section>
  );
}
