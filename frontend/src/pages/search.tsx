import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ImageIcon, LayoutGrid, List, Search } from "lucide-react";
import { useEffect, useId, useState } from "react";

import { SearchFilterControls } from "@/components/search-filter-controls";
import { SearchPreferences } from "@/components/search-preferences";
import { SearchSavedViews } from "@/components/search-saved-views";
import { LibrarySearch } from "@/components/library-search";
import { useCollectionsPane } from "@/lib/collections-pane-context";
import { useMediaQuery } from "@/lib/use-media-query";
import {
  readSearchFilters,
  writeSearchFilters,
  hasSearchFilters,
  searchSorts,
} from "@/lib/search-filters";
import { SearchResultItem } from "@/components/search-evidence";
import { SearchImageInput } from "@/components/search-image-input";
import { uiText } from "@/lib/locale";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { PageHeader } from "@/components/ui/page-header";
import {
  parsedSearchOptions,
  searchPreferencesOptions,
  searchResultsOptions,
  searchStatusOptions,
  type SearchIntent,
} from "@/lib/queries/search";
import { useAuth } from "@/lib/auth-context";
import { ApiError, parseApiError } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { useRouter, useSearchParams } from "@/lib/navigation";
import type { SearchSubjectType } from "@/types/search";

const subjectTypes: SearchSubjectType[] = ["model", "collection", "multipart_model", "document"];

export default function SearchPage() {
  const params = useSearchParams();
  const { user } = useAuth();
  return (
    <SearchContent
      key={`${user?.id ?? "anonymous"}:${params.get("image") === "1" ? "image" : "text"}`}
    />
  );
}

function SearchContent() {
  const desktop = useMediaQuery("(min-width: 768px)");
  const pane = useCollectionsPane();
  const sidebarSearch = desktop && pane?.open && pane.mode === "search";
  const { t } = useI18n();
  const { user } = useAuth();
  const router = useRouter();
  const queryClient = useQueryClient();
  const params = useSearchParams();
  const q = params.get("q") ?? "";
  const imageMode = params.get("image") === "1";
  const sourceModel = /^\d+$/.test(params.get("model") ?? "") ? Number(params.get("model")) : 0;
  const modelId = Number.isSafeInteger(sourceModel) && sourceModel > 0 ? sourceModel : 0;
  const [image, setImage] = useState<File | null>(null);
  const [imageVersion, setImageVersion] = useState(0);
  const [view, setView] = useState<"grid" | "list">("grid");
  const mode = params.get("mode") === "lexical" ? "lexical" : "hybrid";
  const types = subjectTypes.filter((type) => params.getAll("type").includes(type));
  const status = useQuery(searchStatusOptions(user?.id));
  const filters = readSearchFilters(params);
  const filtered = hasSearchFilters(filters);
  const sort = searchSorts.find((value) => value === params.get("sort")) ?? "relevance";
  const wantsParse = params.get("parse") === "1" && !!q.trim() && !imageMode && !modelId;
  const parseFailed = params.get("parse_error") === "1";
  const preference = useQuery(searchPreferencesOptions(user?.id, !imageMode && !modelId));
  const canParse =
    !preference.isError && !!preference.data?.available && preference.data.nl_filters_enabled;
  const parsed = useQuery(parsedSearchOptions(user?.id, q, wantsParse && canParse));
  useEffect(() => {
    if (!wantsParse || preference.isPending || (canParse && parsed.isPending)) return;
    const result = canParse ? parsed.data : undefined;
    const next = result?.parsed
      ? writeSearchFilters(result.filters, result.residual_query, result.sort)
      : new URLSearchParams(params);
    next.delete("parse");
    if (canParse && (!!parsed.error || !!result?.reason)) next.set("parse_error", "1");
    else next.delete("parse_error");
    router.replace(`/search?${next}`);
  }, [
    wantsParse,
    preference.isPending,
    canParse,
    parsed.isPending,
    parsed.data,
    parsed.error,
    params,
    router,
  ]);
  const imageIdentity = useId();
  const intent: SearchIntent = modelId
    ? { kind: "model", modelId }
    : imageMode
      ? image
        ? { kind: "image", image, identity: `${imageIdentity}:${imageVersion}` }
        : { kind: "idle" }
      : {
          kind: "text",
          query: {
            q,
            mode,
            types: types.length ? types : undefined,
            filters: filtered ? filters : undefined,
            sort,
          },
        };
  const options = searchResultsOptions(
    user?.id,
    intent,
    !wantsParse && (!!modelId || (imageMode ? !!image : !!q.trim() || filtered)),
  );
  const queryKey = options.queryKey;
  const results = useInfiniteQuery(options);
  function changeType(type: SearchSubjectType) {
    const next = types.includes(type) ? types.filter((item) => item !== type) : [...types, type];
    const query = new URLSearchParams(params);
    query.delete("type");
    next.forEach((item) => query.append("type", item));
    router.push(`/search?${query}`);
  }
  const inaccessible =
    results.isError && [401, 403, 404].includes(parseApiError(results.error).status);
  const pages = inaccessible ? [] : (results.data?.pages ?? []);
  const first = pages[0];
  const items = pages.flatMap((page) => page.items);
  const resultCount = t(
    results.hasNextPage ? "aiSearch.resultsCountMore" : "aiSearch.resultsCount",
    { count: items.length },
  );
  const capability =
    status.isError && [401, 403, 404].includes(parseApiError(status.error).status)
      ? undefined
      : status.data;
  const preferencesInaccessible =
    preference.isError && [401, 403, 404].includes(parseApiError(preference.error).status);
  const cursorExpired =
    results.error instanceof ApiError &&
    ["search_cursor_expired", "search_cursor_invalid"].includes(results.error.code);
  const modelPending =
    !!modelId &&
    pages.some((page) => Object.values(page.leg_errors).includes("search_model_index_pending"));
  const visualReady =
    !status.isError &&
    (status.data?.legs.some(
      (leg) => leg === "thumbnail" || leg === "multiview" || leg === "point_cloud",
    ) ??
      false);
  function applySearch(next: typeof filters, query: string, order: typeof sort) {
    const updated = writeSearchFilters(next, query, order);
    if (mode === "lexical") updated.set("mode", mode);
    types.forEach((type) => updated.append("type", type));
    router.push(`/search?${updated}`);
  }
  return (
    <div className="@container/search relative flex h-full flex-col overflow-y-auto bg-background md:[@media(min-height:32rem)]:overflow-hidden">
      <div className="shrink-0 px-4 pb-3 pt-6 sm:ps-6 sm:pe-8.5 [&>div]:flex-row [&>div]:justify-between [&_p]:truncate">
        <PageHeader
          actions={
            <Button
              variant="outline"
              size="xs"
              className="shrink-0 @max-[26rem]/search:size-10 @max-[26rem]/search:p-0"
              title={t("aiSearch.backToLibrary")}
              onClick={() => router.push("/")}
            >
              <ArrowLeft className="h-4 w-4" aria-hidden />
              <span className="@max-[26rem]/search:sr-only">{t("aiSearch.backToLibrary")}</span>
            </Button>
          }
          title={uiText("Search")}
          description={
            modelId
              ? t("aiSearch.relatedModels")
              : imageMode
                ? t("aiSearch.searchByImage")
                : q
                  ? t("aiSearch.resultsFor", { query: q })
                  : t("aiSearch.startSearch")
          }
        />
      </div>
      {!imageMode && !modelId && (
        <section
          aria-label={t("aiSearch.searchOptions")}
          className="@container/options shrink-0 px-4 sm:px-6"
        >
          {!sidebarSearch && (
            <div className="mb-4">
              <LibrarySearch />
            </div>
          )}
          <div className="flex flex-wrap gap-2" role="group" aria-label={t("aiSearch.resultTypes")}>
            <Button
              type="button"
              variant="outline"
              size="sm"
              className={types.length === 0 ? "bg-accent text-accent-foreground" : undefined}
              aria-pressed={types.length === 0}
              onClick={() => {
                const next = new URLSearchParams(params);
                next.delete("type");
                router.push(`/search?${next}`);
              }}
            >
              {uiText("All results")}
            </Button>
            {subjectTypes.map((type) => (
              <Button
                key={type}
                type="button"
                variant="outline"
                size="sm"
                className={types.includes(type) ? "bg-accent text-accent-foreground" : undefined}
                aria-pressed={types.includes(type)}
                onClick={() => changeType(type)}
              >
                {t(`aiSearch.type.${type}`)}
              </Button>
            ))}
          </div>
          <div className="mt-2">
            <SearchFilterControls
              key={q}
              filters={filters}
              q={q}
              sort={sort}
              showQuery={false}
              onChange={applySearch}
              actions={
                <div className="flex w-full flex-wrap items-center gap-2 text-xs text-muted-foreground @min-[34rem]/options:ml-auto @min-[34rem]/options:w-auto @min-[34rem]/options:justify-end">
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    className="h-9 @max-[21rem]/options:w-9 @max-[21rem]/options:p-0"
                    title={uiText("Image search")}
                    disabled={!visualReady}
                    onClick={() => router.push("/search?image=1")}
                  >
                    <ImageIcon className="size-4 @min-[21rem]/options:hidden" aria-hidden />
                    <span className="@max-[21rem]/options:sr-only">{uiText("Image search")}</span>
                  </Button>
                  {user && (
                    <SearchSavedViews
                      userId={user.id}
                      filters={{ ...filters, q, sort }}
                      onSelect={(value) => router.push(`/search?${writeSearchFilters(value)}`)}
                    />
                  )}
                  <div className="flex w-full items-center gap-2 @min-[34rem]/options:w-auto">
                    {!!items.length && (
                      <span role="status" className="whitespace-nowrap">
                        {resultCount}
                      </span>
                    )}
                    <div
                      className="ml-auto flex gap-1"
                      role="group"
                      aria-label={t("aiSearch.resultView")}
                    >
                      {(["grid", "list"] as const).map((mode) => (
                        <Button
                          key={mode}
                          variant="ghost"
                          size="xs"
                          className={view === mode ? "bg-accent text-accent-foreground" : undefined}
                          aria-label={t(
                            mode === "grid" ? "aiSearch.gridView" : "aiSearch.listView",
                          )}
                          aria-pressed={view === mode}
                          onClick={() => setView(mode)}
                        >
                          {uiText(mode === "grid" ? "Grid" : "List")}
                        </Button>
                      ))}
                    </div>
                  </div>
                </div>
              }
            />
          </div>
        </section>
      )}
      <div className="relative px-4 py-4 sm:px-6 shrink-0 md:[@media(min-height:32rem)]:min-h-0 md:[@media(min-height:32rem)]:flex-1 md:[@media(min-height:32rem)]:overflow-y-auto md:[@media(min-height:32rem)]:overscroll-y-contain">
        {imageMode && (
          <SearchImageInput
            image={image}
            enabled={visualReady}
            onChange={(file) => {
              setImage(file);
              setImageVersion((value) => value + 1);
            }}
          />
        )}
        {imageMode ? (
          <Button variant="ghost" className="mb-4" onClick={() => router.push("/search")}>
            {t("aiSearch.searchWithWords")}
          </Button>
        ) : (
          visualReady &&
          !!modelId && (
            <Button
              variant="outline"
              className="mb-4"
              onClick={() => router.push("/search?image=1")}
            >
              {t("aiSearch.searchByImage")}
            </Button>
          )
        )}
        {wantsParse && (
          <p role="status" className="mb-3 text-sm text-muted-foreground">
            {t("aiSearch.parsing")}
          </p>
        )}
        {parseFailed && (
          <p role="status" className="mb-3 text-sm text-muted-foreground">
            {t("aiSearch.parseFailed")}
          </p>
        )}
        {status.isError && (
          <div className="mb-3 flex items-center gap-3" role="alert">
            <p>{t("aiSearch.statusError")}</p>
            <Button variant="outline" size="sm" onClick={() => void status.refetch()}>
              {t("aiSearch.retry")}
            </Button>
          </div>
        )}
        {preference.isError && !imageMode && !modelId && (
          <div className="mb-3 flex items-center gap-3" role="alert">
            <p>{t("aiSearch.preferencesLoadError")}</p>
            <Button variant="outline" size="sm" onClick={() => void preference.refetch()}>
              {t("aiSearch.retry")}
            </Button>
          </div>
        )}
        {capability?.remote_hosts.length ? (
          <p className="mb-3 text-sm text-muted-foreground">
            {t("aiSearch.remoteDisclosure", { hosts: capability.remote_hosts.join(", ") })}
          </p>
        ) : null}
        {capability?.backlog && (
          <p role="status" className="mb-3 text-sm text-muted-foreground">
            {t("aiSearch.backlog")}
          </p>
        )}
        {pages.some((page) => page.degraded.length) && (
          <p role="status" className="mb-3 rounded-md bg-warning/10 p-3 text-sm text-foreground">
            {t("aiSearch.degraded")}
          </p>
        )}
        {modelPending && (
          <p role="status" className="mb-3 text-sm text-muted-foreground">
            {t("aiSearch.modelPending")}
          </p>
        )}
        {modelId ? null : imageMode ? (
          !image && <EmptyState icon={Search} title={t("aiSearch.imagePrompt")} />
        ) : !q.trim() && !filtered ? (
          <EmptyState icon={Search} title={t("aiSearch.startSearch")} />
        ) : null}
        {(!!modelId || (imageMode ? !!image : !!q.trim() || filtered)) &&
          (wantsParse ? null : results.isLoading ? (
            <p role="status" className="py-8 text-sm text-muted-foreground">
              {t("aiSearch.searching")}
            </p>
          ) : results.isError && !items.length ? (
            <EmptyState
              title={t(
                results.error instanceof ApiError && results.error.code === "search_timeout"
                  ? "aiSearch.timeout"
                  : "aiSearch.loadError",
              )}
              action={
                <Button variant="outline" onClick={() => void results.refetch()}>
                  {t("aiSearch.retry")}
                </Button>
              }
            />
          ) : items.length ? (
            <section aria-label={t("aiSearch.resultsTitle")}>
              {(imageMode || !!modelId) && (
                <div className="mb-4 flex items-center justify-between gap-3 text-sm text-muted-foreground">
                  <span role="status">{resultCount}</span>
                  <div className="flex gap-1" role="group" aria-label={t("aiSearch.resultView")}>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      className={view === "grid" ? "bg-accent text-accent-foreground" : undefined}
                      aria-label={t("aiSearch.gridView")}
                      aria-pressed={view === "grid"}
                      onClick={() => setView("grid")}
                    >
                      <LayoutGrid className="h-4 w-4" />
                    </Button>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      className={view === "list" ? "bg-accent text-accent-foreground" : undefined}
                      aria-label={t("aiSearch.listView")}
                      aria-pressed={view === "list"}
                      onClick={() => setView("list")}
                    >
                      <List className="h-4 w-4" />
                    </Button>
                  </div>
                </div>
              )}
              <ul
                aria-label={t("aiSearch.resultsTitle")}
                className={
                  view === "grid"
                    ? "grid grid-cols-[repeat(auto-fill,minmax(min(100%,236px),1fr))] gap-4"
                    : "divide-y divide-border border-y border-border"
                }
              >
                {items.map((item) => (
                  <SearchResultItem
                    key={`${item.subject_type}:${item.subject_id}`}
                    item={item}
                    view={view}
                  />
                ))}
              </ul>
            </section>
          ) : (
            <EmptyState
              icon={Search}
              title={t(
                first?.outcome === "no_strong_matches"
                  ? "aiSearch.noStrongMatches"
                  : "aiSearch.noResults",
              )}
              description={t(
                modelId
                  ? "aiSearch.tryRelatedAgain"
                  : imageMode
                    ? "aiSearch.tryAnotherImage"
                    : "aiSearch.tryAnotherQuery",
              )}
              action={
                modelId ? (
                  <Button variant="outline" onClick={() => void results.refetch()}>
                    {t("aiSearch.retry")}
                  </Button>
                ) : undefined
              }
            />
          ))}
        {results.isError && !!items.length && (
          <p role="alert" className="mt-4 text-sm text-destructive">
            {t(cursorExpired ? "aiSearch.cursorExpired" : "aiSearch.loadError")}
          </p>
        )}
        {results.isError && !!items.length && !cursorExpired && (
          <Button
            className="mt-4"
            variant="outline"
            onClick={() =>
              void (results.isFetchNextPageError ? results.fetchNextPage() : results.refetch())
            }
          >
            {t("aiSearch.retry")}
          </Button>
        )}
        {cursorExpired ? (
          <Button
            className="mt-4"
            variant="outline"
            onClick={() => void queryClient.resetQueries({ queryKey, exact: true })}
          >
            {t("aiSearch.restartSearch")}
          </Button>
        ) : (
          !results.isError &&
          results.hasNextPage && (
            <Button
              className="mt-4"
              variant="outline"
              loading={results.isFetchingNextPage}
              onClick={() => void results.fetchNextPage()}
            >
              {t("aiSearch.loadMore")}
            </Button>
          )
        )}
        {user && preference.data && !preferencesInaccessible && !imageMode && !modelId && (
          <div className="mt-4 flex justify-start">
            <SearchPreferences userId={user.id} value={preference.data} />
          </div>
        )}
        {pages.some((page) => page.truncated) && (
          <p className="mt-4 text-xs text-muted-foreground">{t("aiSearch.boundedResults")}</p>
        )}
      </div>
    </div>
  );
}
