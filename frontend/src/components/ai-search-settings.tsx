import { SearchSettingsSnapshot } from "@/components/search-settings-snapshot";
import { SettingsCard, SettingsNotice } from "@/components/settings-card";
import { SETTINGS_FIELD } from "@/components/settings-controls";
import { useEffect, useId, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { Link } from "@/lib/link";
import { useRouter, useSearchParams } from "@/lib/navigation";

import { AiSearchSetup } from "@/components/ai-search-setup";
import { InferenceEndpointForm } from "@/components/inference-endpoint-form";
import { SearchGenerationControls } from "@/components/search-generation-controls";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import {
  searchSettingsOptions,
  useAiSearchCatalog,
  useSearchCommands,
  type AiSearchCatalog,
} from "@/lib/queries/search";
import { getSessionVersion } from "@/lib/session-transport";
import { parseApiError } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { formatBytes } from "@/lib/format";
import { toast } from "@/lib/toast";
import { captureEditingBase } from "@/lib/api/editing";
import type { SearchSettings, SearchSettingsRead } from "@/types/search";

function SettingsForm({
  initial,
  catalog,
  readOnly,
}: {
  initial: SearchSettingsRead;
  catalog: AiSearchCatalog;
  readOnly: boolean;
}) {
  const { t } = useI18n();
  const [original, setOriginal] = useState(initial);
  const [draft, setDraft] = useState(initial.settings);
  const [review, setReview] = useState<
    null | { phase: "required" | "loading" } | { phase: "ready"; snapshot: SearchSettingsRead }
  >(null);
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  const helpId = useId();
  const { models } = catalog;
  const { download: downloadSparse, settings: save, reviewSettings } = useSearchCommands();
  const sparse = models.data?.find(
    (model) => model.id === draft.sparse_model_id && model.modality === "sparse",
  );
  const chat = initial.endpoints.find(
    (endpoint) => endpoint.id === draft.chat_endpoint_id && endpoint.kind === "chat",
  );
  const toggles = [
    ["enabled", "aiSearch.enable", "aiSearch.enableHelp"],
    ["local_models_enabled", "aiSearch.enableLocal", "aiSearch.localPermissionHelp"],
    ["download_enabled", "aiSearch.allowDownloads", "aiSearch.downloadPermissionHelp"],
  ] as const;
  return (
    <form
      className="space-y-4 p-4 sm:p-5"
      aria-label={t("aiSearch.settingsTitle")}
      onSubmit={(event) => {
        event.preventDefault();
        if (readOnly || save.isPending || (review && review.phase !== "ready")) return;
        const target = review?.phase === "ready" ? review.snapshot : original;
        if (target.edit_epoch !== original.edit_epoch) return;
        const payload: SearchSettings = { ...target.settings };
        // SAFETY: draft is the SearchSettings form state; keys index that same shape.
        for (const key of Object.keys(draft) as (keyof SearchSettings)[]) {
          if (JSON.stringify(draft[key]) !== JSON.stringify(original.settings[key]))
            Object.assign(payload, { [key]: draft[key] });
        }
        const session = getSessionVersion();
        save.mutate(
          { payload, base: captureEditingBase(target), session },
          {
            onSuccess: (result) => {
              if (!live.current || session !== getSessionVersion()) return;
              setOriginal(result);
              setDraft(result.settings);
              setReview(null);
              toast.success(t("aiSearch.settingsSaved"));
            },
            onError: (error) => {
              if (!live.current || session !== getSessionVersion()) return;
              const parsed = parseApiError(error);
              if ([0, 401, 403, 404, 412, 428].includes(parsed.status) || parsed.status >= 500)
                setReview({ phase: "required" });
              toast.error(error);
            },
          },
        );
      }}
    >
      <fieldset disabled={readOnly || save.isPending} className="space-y-4">
        <h4 className="text-sm font-semibold">{t("aiSearch.setupPermissions")}</h4>
        <div className="space-y-3">
          {toggles.map(([field, label, help]) => (
            <label key={field} className="flex items-start gap-3 text-sm">
              <Checkbox
                ariaLabel={t(label)}
                ariaDescribedBy={`${helpId}-${field}`}
                checked={draft[field]}
                onChange={(value) =>
                  setDraft({
                    ...draft,
                    [field]: value,
                    sparse_expansion_enabled:
                      field === "local_models_enabled" && !value
                        ? false
                        : draft.sparse_expansion_enabled,
                  })
                }
              />
              <span className="space-y-1">
                <span className="block font-medium">{t(label)}</span>
                <span id={`${helpId}-${field}`} className="block text-xs text-muted-foreground">
                  {t(help)}
                </span>
              </span>
            </label>
          ))}
        </div>
        <p className="max-w-prose text-xs leading-relaxed text-muted-foreground">
          {t("aiSearch.localHelp")}
        </p>
        <section
          className="space-y-3 border-t border-border pt-4"
          aria-label={t("aiSearch.advanced")}
        >
          <h4 className="text-sm font-semibold">{t("aiSearch.advanced")}</h4>
          <fieldset className="mt-3 space-y-3 rounded-md border border-border p-3">
            <legend className="px-1 text-sm font-medium">{t("aiSearch.sparseTitle")}</legend>
            <p className="max-w-prose text-xs leading-relaxed text-muted-foreground">
              {t("aiSearch.sparseHelp")}
            </p>
            <label className="block space-y-1 text-sm">
              {t("aiSearch.sparseModel")}
              <select
                className={`${SETTINGS_FIELD} flex w-full items-center`}
                value={draft.sparse_model_id ?? ""}
                onChange={(event) =>
                  setDraft({
                    ...draft,
                    sparse_model_id: event.target.value || null,
                    sparse_expansion_enabled: false,
                  })
                }
              >
                <option value="">{t("aiSearch.chooseModel")}</option>
                {models.data
                  ?.filter((model) => model.modality === "sparse" && model.curated)
                  .map((model) => (
                    <option key={model.id} value={model.id}>
                      {model.key} ·{" "}
                      {t(model.installed ? "aiSearch.installed" : "aiSearch.downloadRequired")}
                    </option>
                  ))}
              </select>
            </label>
            {sparse && (
              <p className="break-all text-xs text-muted-foreground">
                {sparse.repository}@{sparse.revision} · {sparse.license} ·{" "}
                {formatBytes(sparse.size_bytes)}
              </p>
            )}
            {sparse && !sparse.installed && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                loading={downloadSparse.isPending}
                disabled={
                  !initial.settings.enabled ||
                  !initial.settings.local_models_enabled ||
                  !initial.settings.download_enabled ||
                  !sparse.runtime_available
                }
                onClick={() =>
                  downloadSparse.mutate(
                    { key: sparse.key, session: getSessionVersion() },
                    { onError: toast.error },
                  )
                }
              >
                {t("aiSearch.downloadModel")}
              </Button>
            )}
            <label className="flex items-center gap-2 text-sm">
              <Checkbox
                ariaLabel={t("aiSearch.sparseEnable")}
                checked={draft.sparse_expansion_enabled}
                disabled={
                  !draft.local_models_enabled || !sparse?.installed || !sparse.runtime_available
                }
                onChange={(value) => setDraft({ ...draft, sparse_expansion_enabled: value })}
              />
              {t("aiSearch.sparseEnable")}
            </label>
            {!sparse?.installed && (
              <p className="text-xs text-muted-foreground">{t("aiSearch.sparseMissing")}</p>
            )}
          </fieldset>
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            <label className="space-y-1 text-sm">
              {t("aiSearch.lexicalBackend")}
              <select
                className={`${SETTINGS_FIELD} flex w-full items-center`}
                value={draft.lexical_backend}
                onChange={(event) =>
                  setDraft({
                    ...draft,
                    lexical_backend: event.target.value === "ranked_like" ? "ranked_like" : "auto",
                  })
                }
              >
                <option value="auto">{t("aiSearch.automatic")}</option>
                <option value="ranked_like">{t("aiSearch.rankedLike")}</option>
              </select>
            </label>
            {(
              [
                ["lexical_weight", "aiSearch.lexicalWeight", 0.01, 10, 0.01],
                ["semantic_weight", "aiSearch.semanticWeight", 0.01, 10, 0.01],
                ["rrf_k", "aiSearch.rankSmoothing", 1, 1000, 1],
              ] as const
            ).map(([field, label, min, max, step]) => (
              <label key={field} className="space-y-1 text-sm">
                {t(label)}
                <Input
                  type="number"
                  required
                  min={min}
                  max={max}
                  step={step}
                  value={draft[field]}
                  onChange={(event) => setDraft({ ...draft, [field]: Number(event.target.value) })}
                />
              </label>
            ))}
            <label className="space-y-1 text-sm">
              {t("aiSearch.indexBudget")}
              <Input
                type="number"
                required
                min={1}
                max={1048576}
                value={draft.max_index_bytes / 1048576}
                onChange={(event) =>
                  setDraft({ ...draft, max_index_bytes: Number(event.target.value) * 1048576 })
                }
              />
            </label>
            <label className="space-y-1 text-sm">
              {t("aiSearch.retention")}
              <Input
                type="number"
                required
                min={1}
                max={720}
                value={draft.rollback_retention_hours}
                onChange={(event) =>
                  setDraft({ ...draft, rollback_retention_hours: Number(event.target.value) })
                }
              />
            </label>
            <label className="space-y-1 text-sm">
              {t("aiSearch.queryTimeout")}
              <Input
                type="number"
                required
                min={0.05}
                max={30}
                step={0.05}
                value={draft.query_timeout_seconds}
                onChange={(event) =>
                  setDraft({ ...draft, query_timeout_seconds: Number(event.target.value) })
                }
              />
            </label>
            <label className="space-y-1 text-sm">
              {t("aiSearch.semanticFloor")}
              <Input
                type="number"
                required
                min={-1}
                max={1}
                step={0.01}
                value={draft.semantic_floor}
                onChange={(event) =>
                  setDraft({ ...draft, semantic_floor: Number(event.target.value) })
                }
              />
            </label>
          </div>
          <label className="mt-3 block space-y-1 text-sm">
            {t("aiSearch.instanceTimezone")}
            <Input
              required
              maxLength={128}
              value={draft.timezone}
              onChange={(event) => setDraft({ ...draft, timezone: event.target.value })}
            />
          </label>
          <label className="mt-3 block space-y-1 text-sm">
            {t("aiSearch.chatEndpoint")}
            <select
              className={`${SETTINGS_FIELD} flex w-full items-center`}
              value={draft.chat_endpoint_id ?? ""}
              onChange={(event) => {
                const endpoint = initial.endpoints.find(
                  (item) => item.id === Number(event.target.value),
                );
                setDraft({
                  ...draft,
                  chat_endpoint_id: event.target.value ? Number(event.target.value) : null,
                  captions_enabled: draft.captions_enabled && !!endpoint?.supports_images,
                  nl_filters_enabled: draft.nl_filters_enabled && !!endpoint,
                });
              }}
            >
              <option value="">{t("aiSearch.none")}</option>
              {initial.endpoints
                .filter((endpoint) => endpoint.kind === "chat")
                .map((endpoint) => (
                  <option key={endpoint.id} value={endpoint.id}>
                    {endpoint.model} · {endpoint.host}
                  </option>
                ))}
            </select>
          </label>
          <div className="mt-3 space-y-2">
            {(
              [
                ["send_rendered_images", "aiSearch.sendRenderedImages"],
                ["send_query_images", "aiSearch.sendQueryImages"],
                ["captions_enabled", "aiSearch.enableCaptions"],
                ["nl_filters_enabled", "aiSearch.enableNl"],
              ] as const
            ).map(([field, label]) => (
              <label key={field} className="flex items-center gap-2 text-sm">
                <Checkbox
                  ariaLabel={t(label)}
                  ariaDescribedBy={`${helpId}-${field}`}
                  checked={draft[field]}
                  disabled={
                    field === "captions_enabled"
                      ? !chat?.supports_images || !draft.send_rendered_images
                      : field === "nl_filters_enabled" && !chat
                  }
                  onChange={(value) =>
                    setDraft({
                      ...draft,
                      [field]: value,
                      captions_enabled:
                        field === "send_rendered_images" && !value
                          ? false
                          : field === "captions_enabled"
                            ? value
                            : draft.captions_enabled,
                    })
                  }
                />
                {t(label)}
              </label>
            ))}
          </div>
          <p className="mt-2 text-xs text-muted-foreground">{t("aiSearch.captionRequirements")}</p>
        </section>
        {save.isError && (
          <p role="alert" className="text-sm text-destructive">
            {t("aiSearch.settingsError")}
          </p>
        )}
        {review && (
          <section
            aria-label={t("library.latestVersion")}
            className="space-y-3 rounded-md border border-border p-3"
          >
            <p role="alert">{t("library.saveUnconfirmed")}</p>
            <Button
              size="sm"
              type="button"
              variant="outline"
              loading={review.phase === "loading"}
              onClick={async () => {
                const session = getSessionVersion();
                setReview({ phase: "loading" });
                try {
                  const snapshot = await reviewSettings(session);
                  if (live.current && session === getSessionVersion())
                    setReview({ phase: "ready", snapshot });
                } catch (error) {
                  if (!live.current || session !== getSessionVersion()) return;
                  setReview({ phase: "required" });
                  toast.error(error);
                }
              }}
            >
              {t("library.reviewLatest")}
            </Button>
            {review.phase === "ready" && (
              <>
                <SearchSettingsSnapshot snapshot={review.snapshot} catalog={catalog} />
                {review.snapshot.edit_epoch !== original.edit_epoch && (
                  <p role="alert">{t("aiSearch.historyChanged")}</p>
                )}
                <Button
                  size="sm"
                  type="button"
                  variant="outline"
                  onClick={() => {
                    setOriginal(review.snapshot);
                    setDraft(review.snapshot.settings);
                    setReview(null);
                    save.reset();
                  }}
                >
                  {t("library.useLatest")}
                </Button>
              </>
            )}
          </section>
        )}
        <Button
          size="sm"
          type="submit"
          loading={save.isPending}
          disabled={Boolean(
            review &&
            (review.phase !== "ready" || review.snapshot.edit_epoch !== original.edit_epoch),
          )}
        >
          {t(review?.phase === "ready" ? "library.retryDraft" : "aiSearch.saveSettings")}
        </Button>
      </fieldset>
    </form>
  );
}

type AiSearchView = "indexes" | "servers" | "technical";

const AI_SEARCH_SETTINGS = "/settings?section=ai-search";

function aiSearchViewHref(view: AiSearchView, server?: number | "new") {
  const params = new URLSearchParams({ section: "ai-search", "ai-view": view });
  if (server !== undefined) params.set("server", String(server));
  return `/settings?${params}`;
}

export function AiSearchSettings() {
  const { t } = useI18n();
  const router = useRouter();
  const params = useSearchParams();
  const view = params.get("ai-view");
  const section = view === "indexes" || view === "servers" || view === "technical" ? view : "setup";
  const [changing, setChanging] = useState(false);
  const settings = useQuery(searchSettingsOptions());
  const server = params.get("server");
  const editing =
    server === "new"
      ? "new"
      : settings.data?.endpoints.find((endpoint) => String(endpoint.id) === server);
  const denied = settings.isError && [401, 403, 404].includes(parseApiError(settings.error).status);
  const content = useRef<HTMLDivElement>(null);
  // A subview replaces the links that opened it. Restore the matching link
  // after the Settings frame resets its scroll, including on browser Back.
  const destination =
    section === "setup"
      ? AI_SEARCH_SETTINGS
      : aiSearchViewHref(section, section === "servers" && server === "new" ? "new" : undefined);
  const previous = useRef(destination);
  useEffect(() => {
    if (!settings.data || denied || previous.current === destination) return;
    const target = section === "setup" ? previous.current : AI_SEARCH_SETTINGS;
    previous.current = destination;
    content.current?.querySelector<HTMLAnchorElement>(`a[href="${target}"]`)?.focus();
  }, [denied, destination, section, settings.data]);
  const catalog = useAiSearchCatalog(!!settings.data && !denied);
  const { importEndpoint: fromEnvironment } = useSearchCommands();
  const refresh = () => {
    void settings.refetch();
  };
  return (
    <div
      key={section}
      ref={content}
      className={section === "setup" ? "settings-grouped" : "settings-grouped settings-ai-subpage"}
    >
      {settings.isError && (
        <SettingsNotice
          role="alert"
          tone="danger"
          title={t("aiSearch.settingsLoadError")}
          action={
            <Button variant="outline" size="sm" onClick={refresh}>
              {t("aiSearch.retry")}
            </Button>
          }
        />
      )}
      {denied ? null : !settings.data ? (
        <p role="status" className="p-5 text-sm">
          {t("aiSearch.loading")}
        </p>
      ) : (
        <>
          {section === "setup" ? (
            <>
              <fieldset disabled={settings.isError} className="min-w-0">
                <AiSearchSetup
                  settings={settings.data}
                  catalog={catalog}
                  changing={false}
                  onChangingChange={setChanging}
                />
              </fieldset>
              <Modal
                open={changing}
                onClose={() => setChanging(false)}
                title={t("AI Search setup")}
                description={t("Choose where search runs before preparing your Library.")}
                bodyClassName="p-0"
              >
                <fieldset disabled={settings.isError} className="min-w-0">
                  <AiSearchSetup
                    settings={settings.data}
                    catalog={catalog}
                    changing
                    onChangingChange={setChanging}
                  />
                </fieldset>
              </Modal>
              <SettingsCard
                title={t("Setup and options")}
                description={t("Search types, AI servers and technical limits.")}
              >
                <div className="settings-list-row">
                  <div>
                    <p className="settings-list-title">{t("aiSearch.navIndexes")}</p>
                    <p className="settings-list-meta">
                      {t("Text, thumbnail, multiple views and optional point-cloud geometry")}
                    </p>
                  </div>
                  <Button variant="outline" size="sm" asChild>
                    <Link href={aiSearchViewHref("indexes")}>{t("Manage indexes")}</Link>
                  </Button>
                </div>
                <div className="settings-list-row">
                  <div>
                    <p className="settings-list-title">{t("aiSearch.navServers")}</p>
                    <p className="settings-list-meta">
                      {t("Embedding or chat endpoints with explicit data permissions")}
                    </p>
                  </div>
                  <div>
                    <Button variant="outline" size="sm" asChild>
                      <Link href={aiSearchViewHref("servers")}>{t("Manage servers")}</Link>
                    </Button>
                    <Button variant="ghost" size="sm" asChild>
                      <Link href={aiSearchViewHref("servers", "new")}>
                        {t("aiSearch.newEndpoint")}
                      </Link>
                    </Button>
                  </div>
                </div>
                <div className="settings-list-row">
                  <div>
                    <p className="settings-list-title">{t("Technical options")}</p>
                    <p className="settings-list-meta">
                      {t("Permissions, expansion, limits, retention and timeout")}
                    </p>
                  </div>
                  <Button variant="outline" size="sm" asChild>
                    <Link href={aiSearchViewHref("technical")}>{t("Technical settings")}</Link>
                  </Button>
                </div>
              </SettingsCard>
            </>
          ) : (
            <>
              <Button variant="ghost" size="sm" className="self-start" asChild>
                <Link href={AI_SEARCH_SETTINGS}>
                  <ArrowLeft className="size-4" aria-hidden />
                  {t("Back to AI Search")}
                </Link>
              </Button>
              {section === "indexes" ? (
                <SettingsCard title={t("aiSearch.navIndexes")}>
                  <fieldset disabled={settings.isError} className="min-w-0">
                    <SearchGenerationControls settings={settings.data} catalog={catalog} />
                  </fieldset>
                </SettingsCard>
              ) : section === "technical" ? (
                <SettingsCard
                  title={t("Technical settings")}
                  description={t("aiSearch.technicalIntro")}
                >
                  <SettingsForm
                    initial={settings.data}
                    catalog={catalog}
                    readOnly={settings.isError}
                  />
                </SettingsCard>
              ) : (
                <SettingsCard
                  title={t(
                    !editing
                      ? "aiSearch.endpoints"
                      : editing === "new"
                        ? "aiSearch.newEndpoint"
                        : "aiSearch.editEndpoint",
                  )}
                  description={!editing ? t("aiSearch.serversIntro") : undefined}
                >
                  <fieldset disabled={settings.isError} className="min-w-0 space-y-3 py-3">
                    {!editing ? (
                      <>
                        {settings.data.endpoints.length ? (
                          <ul className="divide-y divide-border rounded-md border border-border">
                            {settings.data.endpoints.map((endpoint) => (
                              <li
                                key={endpoint.id}
                                className="flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between"
                              >
                                <div className="min-w-0">
                                  <p className="break-words text-sm font-semibold">
                                    {endpoint.model}
                                  </p>
                                  <p className="mt-1 break-all text-xs text-muted-foreground">
                                    {endpoint.host} ·{" "}
                                    {t(
                                      endpoint.kind === "embedding"
                                        ? "aiSearch.embeddingEndpoint"
                                        : "aiSearch.chatEndpoint",
                                    )}
                                  </p>
                                </div>
                                <Button variant="outline" size="sm" asChild>
                                  <Link href={aiSearchViewHref("servers", endpoint.id)}>
                                    {t("aiSearch.editServer", { model: endpoint.model })}
                                  </Link>
                                </Button>
                              </li>
                            ))}
                          </ul>
                        ) : (
                          <p className="rounded-md border border-border p-4 text-sm text-muted-foreground">
                            {t("aiSearch.noServers")}
                          </p>
                        )}
                        <Button size="sm" asChild>
                          <Link href={aiSearchViewHref("servers", "new")}>
                            {t("aiSearch.newEndpoint")}
                          </Link>
                        </Button>
                        {settings.data.environment_endpoints.map((kind) => (
                          <Button
                            size="sm"
                            key={kind}
                            variant="outline"
                            loading={fromEnvironment.isPending}
                            onClick={() =>
                              fromEnvironment.mutate(
                                { kind, session: getSessionVersion() },
                                { onError: toast.error },
                              )
                            }
                          >
                            {t(
                              kind === "embedding"
                                ? "aiSearch.importEmbeddingEnvironment"
                                : "aiSearch.importChatEnvironment",
                            )}
                          </Button>
                        ))}
                      </>
                    ) : (
                      <div className="space-y-4">
                        <Button variant="ghost" size="sm" asChild>
                          <Link href={aiSearchViewHref("servers")}>
                            {t("aiSearch.backToServers")}
                          </Link>
                        </Button>
                        <InferenceEndpointForm
                          key={editing === "new" ? editing : editing.id}
                          initial={editing === "new" ? undefined : editing}
                          onSaved={() => router.replace(aiSearchViewHref("servers"))}
                        />
                      </div>
                    )}
                  </fieldset>
                </SettingsCard>
              )}
            </>
          )}
        </>
      )}
    </div>
  );
}
