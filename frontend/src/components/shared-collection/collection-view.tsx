import { useRef, useState, type ReactNode } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { Box, ChevronRight, LayoutGrid, List, Search } from "lucide-react";

import { MarkdownView } from "@/components/markdown-view";
import { SharedPage } from "@/components/shared-page";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { sharedModelThumbnailUrl } from "@/lib/api/sharing";
import { userMessage } from "@/lib/errors";
import { StaticLink } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { useSearchParams } from "@/lib/navigation";
import { sharedModelsOptions } from "@/lib/queries/sharing";
import { useDocumentTitle } from "@/lib/use-document-title";
import { useOverflow } from "@/lib/use-overflow";
import { usePageScroll } from "@/lib/use-page-scroll";
import { cn } from "@/lib/utils";
import type { SharedCollectionRead, SharedCover, SharedModelSummary } from "@/types/sharing";
import { PublicImage } from "@/components/public-image";
import { useSharedSearch } from "./use-shared-search";

const README_HEIGHT = 192;

export function SharedCollectionView({
  token,
  collection,
  list,
  onListChange,
  top,
  onLeave,
}: {
  token: string;
  collection: SharedCollectionRead;
  list: boolean;
  onListChange: (list: boolean) => void;
  top: number;
  onLeave: (place: { search: string; top: number }) => void;
}) {
  usePageScroll(top);
  useDocumentTitle(`${collection.name} · PrintStash`);
  const params = useSearchParams().toString();
  const onOpen = () => onLeave({ search: params && `?${params}`, top: window.scrollY });
  const { search, draft, type, commit, clear } = useSharedSearch();
  const models = useInfiniteQuery(sharedModelsOptions(token, search));
  const items = models.data?.pages.flatMap((page) => page.items);
  return (
    <SharedPage page="collection">
      <div className="flex flex-wrap items-center justify-between gap-5">
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-4 gap-y-1">
          <h1 className="text-balance wrap-anywhere text-3xl font-semibold leading-tight tracking-tight">
            {collection.name}
          </h1>
          <span className="text-sm text-muted-foreground" aria-live="polite">
            {items && !models.hasNextPage
              ? uiText("counts.models", { count: items.length })
              : uiText("vault.models")}
          </span>
        </div>
        <div className="flex min-w-0 items-center gap-3 max-sm:w-full">
          <form
            role="search"
            className="relative min-w-0 flex-1 sm:w-80"
            onSubmit={(event) => {
              event.preventDefault();
              commit(draft);
            }}
          >
            <Search
              className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
              aria-hidden
            />
            <Input
              type="search"
              value={draft}
              maxLength={200}
              onChange={(event) => type(event.target.value)}
              placeholder={uiText("sharing.searchModels")}
              aria-label={uiText("sharing.searchModels")}
              className="pl-9"
            />
          </form>
          <ViewSelector list={list} onChange={onListChange} />
        </div>
      </div>
      {(collection.cover || collection.readme || collection.allow_requests) && (
        <div className="mt-4 flex items-start gap-5">
          {collection.cover && <CollectionCover token={token} cover={collection.cover} />}
          <div className="min-w-0 space-y-3 wrap-anywhere">
            {collection.allow_requests && (
              <p className="text-sm text-muted-foreground">{uiText("sharing.requestsHint")}</p>
            )}
            {collection.readme && <SharedReadme source={collection.readme} />}
          </div>
        </div>
      )}
      <div className="mt-6" aria-busy={models.isFetching || undefined}>
        {models.isPending ? (
          <ModelList list={list} label={uiText("Loading…")}>
            {Array.from({ length: 12 }, (_, index) => (
              <li key={index}>
                <Skeleton className={list ? "m-3 h-16 w-20" : "aspect-[4/3] w-full rounded-lg"} />
                {!list && <Skeleton className="mt-2 h-4 w-2/3" />}
              </li>
            ))}
          </ModelList>
        ) : items && items.length > 0 ? (
          <ModelList list={list} label={uiText("vault.models")}>
            {items.map((model) => (
              <SharedModelCard
                list={list}
                key={model.ref}
                token={token}
                model={model}
                onOpen={onOpen}
              />
            ))}
          </ModelList>
        ) : items ? (
          <EmptyState
            icon={Box}
            title={search ? uiText("sharing.noMatch") : uiText("sharing.emptyCollection")}
            action={
              search ? (
                <Button type="button" variant="outline" onClick={clear}>
                  {uiText("sharing.clearSearch")}
                </Button>
              ) : undefined
            }
          />
        ) : null}
        {models.error ? (
          <ErrorState
            className="mt-4"
            message={userMessage(models.error)}
            retryLabel={uiText("Retry")}
            retrying={models.isFetching}
            onRetry={() => void (items ? models.fetchNextPage() : models.refetch())}
          />
        ) : (
          models.hasNextPage && (
            <div className="mt-6 flex justify-center">
              <Button
                type="button"
                variant="outline"
                loading={models.isFetchingNextPage}
                onClick={() => void models.fetchNextPage()}
              >
                {uiText("Load more")}
              </Button>
            </div>
          )
        )}
      </div>
    </SharedPage>
  );
}

function ViewSelector({ list, onChange }: { list: boolean; onChange: (list: boolean) => void }) {
  return (
    <div
      role="group"
      aria-label={uiText("Collection layout")}
      className="flex shrink-0 gap-0.5 rounded-md border border-border bg-card p-0.5"
    >
      {[
        { value: false, icon: LayoutGrid, label: uiText("aiSearch.gridView") },
        { value: true, icon: List, label: uiText("aiSearch.listView") },
      ].map(({ value, icon: Icon, label }) => (
        <Button
          type="button"
          key={label}
          variant="ghost"
          size="icon-sm"
          className="size-8 text-muted-foreground aria-pressed:bg-accent aria-pressed:text-accent-foreground"
          aria-pressed={list === value}
          aria-label={label}
          title={label}
          onClick={() => onChange(value)}
        >
          <Icon className="size-4" aria-hidden />
        </Button>
      ))}
    </div>
  );
}

function CollectionCover({ token, cover }: { token: string; cover: SharedCover }) {
  const paths =
    cover.kind === "image"
      ? [cover.url]
      : cover.model_refs.map((ref) => sharedModelThumbnailUrl(token, ref));
  return (
    <div
      className={cn(
        "hidden aspect-[4/3] w-56 shrink-0 gap-px overflow-hidden rounded-lg border border-border bg-muted sm:grid",
        paths.length > 1 && "grid-cols-2",
        paths.length > 2 && "grid-rows-2",
      )}
    >
      {paths.map((path) => (
        <div key={path} className="grid min-h-0 min-w-0 place-items-center">
          <PublicImage
            path={path}
            placeholder={<Box className="size-6 text-muted-foreground" aria-hidden />}
            className={cover.kind === "image" ? "object-cover" : undefined}
          />
        </div>
      ))}
    </div>
  );
}

function SharedReadme({ source }: { source: string }) {
  const content = useRef<HTMLDivElement>(null);
  const overflows = useOverflow(content, README_HEIGHT);
  const [expanded, setExpanded] = useState(false);
  return (
    <div className="max-w-[75ch]">
      <div className="overflow-hidden" style={expanded ? undefined : { maxHeight: README_HEIGHT }}>
        <div ref={content}>
          <MarkdownView source={source} publicImages />
        </div>
      </div>
      {overflows && (
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="-ml-3 mt-1"
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
        >
          {expanded ? uiText("Show less") : uiText("Show more")}
        </Button>
      )}
    </div>
  );
}

function ModelList({
  list,
  label,
  children,
}: {
  list: boolean;
  label: string;
  children: ReactNode;
}) {
  return (
    <ul
      aria-label={label}
      className={
        list
          ? "divide-y divide-border rounded-lg border border-border bg-card"
          : "grid grid-cols-2 gap-4 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 xl:gap-5"
      }
    >
      {children}
    </ul>
  );
}

function SharedModelCard({
  token,
  model,
  list,
  onOpen,
}: {
  token: string;
  model: SharedModelSummary;
  list: boolean;
  onOpen: () => void;
}) {
  return (
    <li className="min-w-0">
      <StaticLink
        href={`/share/collection/${encodeURIComponent(token)}/${encodeURIComponent(model.ref)}`}
        title={model.name}
        onClick={onOpen}
        className={cn(
          "group flex h-full overflow-hidden transition-colors duration-press focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
          list
            ? "items-center gap-4 rounded-lg px-4 py-3 hover:bg-muted"
            : "flex-col rounded-lg border border-border bg-card hover:border-input hover:bg-muted",
        )}
      >
        <span
          className={cn(
            "grid aspect-[4/3] shrink-0 place-items-center overflow-hidden bg-muted",
            list ? "w-20 rounded-md" : "w-full",
          )}
        >
          <PublicImage
            path={model.has_thumbnail ? sharedModelThumbnailUrl(token, model.ref) : null}
            placeholder={<Box className="size-8 text-muted-foreground" aria-hidden />}
          />
        </span>
        <span
          className={cn(
            "flex min-w-0 flex-1 items-center justify-between gap-3 text-sm font-medium leading-5",
            !list && "p-4",
          )}
        >
          <span className="text-balance wrap-anywhere">{model.name}</span>
          <ChevronRight
            className="size-4 shrink-0 text-muted-foreground group-hover:text-foreground"
            aria-hidden
          />
        </span>
      </StaticLink>
    </li>
  );
}
