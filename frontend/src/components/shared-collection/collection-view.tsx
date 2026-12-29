import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { Box, Search } from "lucide-react";

import { MarkdownView } from "@/components/markdown-view";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { sharedModelThumbnailUrl } from "@/lib/api/sharing";
import { userMessage } from "@/lib/errors";
import { StaticLink } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import { sharedModelsOptions } from "@/lib/queries/sharing";
import { cn } from "@/lib/utils";
import type { SharedCollectionRead, SharedCover, SharedModelSummary } from "@/types/sharing";
import { PublicImage } from "./public-image";

const SEARCH_PAUSE_MS = 250;
const README_HEIGHT = 192;

export function SharedCollectionView({
  token,
  collection,
  top,
  onLeave,
}: {
  token: string;
  collection: SharedCollectionRead;
  /** Where the visitor left the list, to return there from a Model. */
  top: number;
  onLeave: (place: { search: string; top: number }) => void;
}) {
  useLayoutEffect(() => window.scrollTo(0, top), [top]);
  useEffect(() => {
    document.title = `${collection.name} · PrintStash`;
  }, [collection.name]);
  const search = useSearchParams().toString();
  return (
    <div className="min-h-screen bg-background text-foreground">
      <header className="flex items-start gap-5 border-b border-border bg-card px-4 py-5 md:px-6">
        {collection.cover && <CollectionCover token={token} cover={collection.cover} />}
        <div className="min-w-0 flex-1">
          <p className="text-xs text-muted-foreground">{uiText("sharing.sharedCollection")}</p>
          <h1 className="mt-1 text-balance wrap-anywhere text-2xl font-semibold leading-tight tracking-tight">
            {collection.name}
          </h1>
          {collection.allow_requests && (
            <p className="mt-1 text-sm text-muted-foreground">{uiText("sharing.requestsHint")}</p>
          )}
          {collection.readme && <SharedReadme source={collection.readme} />}
        </div>
      </header>
      <main className="px-4 py-5 md:px-6">
        <SharedModels
          token={token}
          onOpen={() => onLeave({ search: search && `?${search}`, top: window.scrollY })}
        />
      </main>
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

/** A long description starts short, so the Models stay in view. */
function SharedReadme({ source }: { source: string }) {
  const content = useRef<HTMLDivElement>(null);
  const [overflows, setOverflows] = useState(false);
  const [expanded, setExpanded] = useState(false);
  useLayoutEffect(() => {
    const element = content.current;
    if (!element) return;
    const measure = () => setOverflows(element.scrollHeight > README_HEIGHT);
    measure();
    if (!("ResizeObserver" in window)) return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [source]);
  return (
    <div className="mt-3 max-w-[75ch]">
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

function useSharedSearch() {
  const path = usePathname();
  const params = useSearchParams();
  const router = useRouter();
  const search = params.get("q") ?? "";
  const [draft, setDraft] = useState(search);
  const pause = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (pause.current) clearTimeout(pause.current);
    },
    [],
  );
  function commit(value: string) {
    if (pause.current) clearTimeout(pause.current);
    const text = value.trim();
    router.replace(text ? `${path}?${new URLSearchParams({ q: text })}` : path);
  }
  return {
    search,
    draft,
    commit,
    type(value: string) {
      setDraft(value);
      if (pause.current) clearTimeout(pause.current);
      pause.current = setTimeout(() => commit(value), SEARCH_PAUSE_MS);
    },
    clear() {
      setDraft("");
      commit("");
    },
  };
}

function SharedModels({ token, onOpen }: { token: string; onOpen: () => void }) {
  const { search, draft, type, commit, clear } = useSharedSearch();
  const models = useInfiniteQuery(sharedModelsOptions(token, search));
  const items = models.data?.pages.flatMap((page) => page.items);
  return (
    <section aria-labelledby="shared-models-heading">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="shared-models-heading" className="text-base font-semibold">
          {uiText("vault.models")}
        </h2>
        <form
          role="search"
          className="relative w-full sm:w-80"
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
      </div>
      <div className="mt-4" aria-busy={models.isFetching || undefined}>
        {models.isPending ? (
          <ModelGrid label={uiText("Loading…")}>
            {Array.from({ length: 12 }, (_, index) => (
              <li key={index}>
                <Skeleton className="aspect-[4/3] w-full rounded-lg" />
                <Skeleton className="mt-2 h-4 w-2/3" />
              </li>
            ))}
          </ModelGrid>
        ) : items && items.length > 0 ? (
          <ModelGrid label={uiText("vault.models")}>
            {items.map((model) => (
              <SharedModelCard key={model.ref} token={token} model={model} onOpen={onOpen} />
            ))}
          </ModelGrid>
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
    </section>
  );
}

function ModelGrid({ label, children }: { label: string; children: ReactNode }) {
  return (
    <ul
      aria-label={label}
      className="grid grid-cols-2 gap-4 sm:grid-cols-[repeat(auto-fill,minmax(13rem,1fr))]"
    >
      {children}
    </ul>
  );
}

function SharedModelCard({
  token,
  model,
  onOpen,
}: {
  token: string;
  model: SharedModelSummary;
  onOpen: () => void;
}) {
  return (
    <li className="min-w-0">
      <StaticLink
        href={`/share/collection/${encodeURIComponent(token)}/${encodeURIComponent(model.ref)}`}
        title={model.name}
        onClick={onOpen}
        className="block overflow-hidden rounded-lg border border-border bg-card transition-colors duration-press hover:border-input focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <span className="grid aspect-[4/3] place-items-center overflow-hidden bg-muted">
          <PublicImage
            path={model.has_thumbnail ? sharedModelThumbnailUrl(token, model.ref) : null}
            placeholder={<Box className="size-8 text-muted-foreground" aria-hidden />}
          />
        </span>
        <span className="block px-3 py-2.5 text-sm font-medium leading-5">
          <span className="line-clamp-2 wrap-anywhere">{model.name}</span>
        </span>
      </StaticLink>
    </li>
  );
}
