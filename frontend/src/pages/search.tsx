import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, LayoutGrid, List, Search, CircleAlert } from "lucide-react";
import { useEffect, useId, useState } from "react";

import { SearchFilterControls } from "@/components/search-filter-controls";
import { SearchPreferences } from "@/components/search-preferences";
import { SearchSavedViews } from "@/components/search-saved-views";
import { LibrarySearch } from "@/components/library-search";
import { useCollectionsPane } from "@/lib/collections-pane-context";
import { useMediaQuery } from "@/lib/use-media-query";
import { savedViewHref } from "@/features/library/filters";
import { useSearchPlace } from "@/lib/use-search-place";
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
import { Segmented } from "@/components/ui/segmented";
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
import type { MessageKey } from "@/lib/locale";
import { useRouter, useSearchParams } from "@/lib/navigation";
import type { SearchSubjectType } from "@/types/search";

const subjectTypes: SearchSubjectType[] = ["model", "collection", "multipart_model", "document"];

type ResultType = SearchSubjectType | "all";
const resultTypes: { value: ResultType; name: MessageKey }[] = [
  { value: "all", name: "All" },
  { value: "model", name: "vault.models" },
  { value: "collection", name: "Collections" },
  { value: "multipart_model", name: "vault.multipart" },
  { value: "document", name: "vault.documents" },
];

type ResultView = "grid" | "list";
const resultViews = [
  { value: "grid", label: "aiSearch.gridView", Icon: LayoutGrid },
  { value: "list", label: "aiSearch.listView", Icon: List },
] as const;

function ResultViewSwitch({
  view,
  onChange,
}: {
  view: ResultView;
  onChange: (view: ResultView) => void;
}) {
  const { t } = useI18n();
  return (
    <div className="ml-auto flex gap-1" role="group" aria-label={t("aiSearch.resultView")}>
      {resultViews.map(({ value, label, Icon }) => (
        <Button
          key={value}
          type="button"
          variant="ghost"
          size="icon-sm"
          className={view === value ? "bg-accent text-accent-foreground" : undefined}
          aria-label={t(label)}
          title={t(label)}
          aria-pressed={view === value}
          onClick={() => onChange(value)}
        >
          <Icon className="size-4" aria-hidden />
        </Button>
      ))}
    </div>
  );
}

function SearchHeader({ description }: { description: string | undefined }) {
  const { t } = useI18n();
  const router = useRouter();
  return (
    <div className="shrink-0 px-4 pb-3 pt-6 sm:px-6 [&>div]:flex-row [&>div]:justify-between [&_p]:truncate">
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
        description={description}
      />
    </div>
  );
}

function PlaceFailure({
  place,
  onRetry,
}: {
  place: "failed" | "unavailable";
  onRetry: () => void;
}) {
  const { t } = useI18n();
  if (place === "unavailable")
    return (
      <EmptyState
        icon={CircleAlert}
        title={t("library.collectionUnavailable")}
        description={t("library.collectionUnavailableHelp")}
      />
    );
  return (
    <EmptyState
      icon={CircleAlert}
      title={t("aiSearch.loadError")}
      action={
        <Button variant="outline" onClick={onRetry}>
          {t("aiSearch.retry")}
        </Button>
      }
    />
  );
}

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
  const [view, setView] = useState<ResultView>("grid");
  const mode = params.get("mode") === "lexical" ? "lexical" : "hybrid";
  const types = subjectTypes.filter((type) => params.getAll("type").includes(type));
  const status = useQuery(searchStatusOptions(user?.id));
  const filters = readSearchFilters(params);
  const filtered = hasSearchFilters(filters);
  const { place, retry: retryPlace } = useSearchPlace(
    filters.collection_id ?? null,
    filters.collection ?? null,
  );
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
    !wantsParse &&
      (!!modelId || (imageMode ? !!image : place === "ready" && (!!q.trim() || filtered))),
  );
  const queryKey = options.queryKey;
  const results = useInfiniteQuery(options);
  function changeType(type: ResultType) {
    const query = new URLSearchParams(params);
    query.delete("type");
    if (type !== "all") query.set("type", type);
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
  const countInField = desktop && !sidebarSearch;
  const count = !!items.length && (
    <span role="status" className="whitespace-nowrap text-xs text-muted-foreground">
      {resultCount}
    </span>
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
  const textual = !modelId && !imageMode;
  const lostPlace = textual && (place === "failed" || place === "unavailable") ? place : null;
  const guidesMayHide =
    textual && !!q.trim() && results.isSuccess && (types.includes("document") || !items.length);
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
      <SearchHeader
        description={
          modelId
            ? t("aiSearch.relatedModels")
            : imageMode
              ? t("aiSearch.searchByImage")
              : sidebarSearch && q
                ? t("aiSearch.resultsFor", { query: q })
                : undefined
        }
      />
      {!imageMode && !modelId && (
        <section
          aria-label={t("aiSearch.searchOptions")}
          className="@container/options shrink-0 px-4 sm:px-6"
        >
          {!sidebarSearch && (
            <div className="mb-3">
              <LibrarySearch placement="page" trailing={countInField ? count : undefined} />
            </div>
          )}
          <SearchFilterControls
            key={q}
            filters={filters}
            q={q}
            sort={sort}
            onChange={applySearch}
            leading={
              <Segmented
                label={t("aiSearch.resultTypes")}
                value={types.length > 1 ? undefined : (types[0] ?? "all")}
                options={resultTypes.map(({ value, name }) => ({ value, label: t(name) }))}
                onChange={changeType}
              />
            }
            actions={
              <>
                {user && (
                  <SearchSavedViews
                    filters={{
                      ...filters,
                      q,
                      sort,
                      section: "search",
                      mode,
                      result_types: types,
                    }}
                    onSelect={(saved) => router.push(savedViewHref(saved, user.is_superuser))}
                  />
                )}
                <div className="flex items-center gap-2 @max-[34rem]/options:w-full">
                  {!countInField && count}
                  <ResultViewSwitch view={view} onChange={setView} />
                </div>
              </>
            }
          />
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
          <EmptyState
            icon={Search}
            title={t("aiSearch.startSearch")}
            description={t("aiSearch.keywordHelp")}
          />
        ) : null}
        {lostPlace && <PlaceFailure place={lostPlace} onRetry={() => void retryPlace()} />}
        {(!!modelId || (imageMode ? !!image : !!q.trim() || filtered)) &&
          !lostPlace &&
          (wantsParse ? null : results.isLoading || place === "resolving" ? (
            <p role="status" className="py-8 text-sm text-muted-foreground">
              {t("aiSearch.searching")}
            </p>
          ) : results.isError && !items.length ? (
            <EmptyState
              icon={CircleAlert}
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
                  <ResultViewSwitch view={view} onChange={setView} />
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
        {guidesMayHide && (
          <p role="note" className="mt-4 text-sm text-muted-foreground">
            {t("aiSearch.attachedGuides")}
          </p>
        )}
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
