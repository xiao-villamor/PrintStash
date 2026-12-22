"use client";

import { SETTINGS_BUTTON, SETTINGS_BUTTON_PRIMARY } from "@/components/settings-controls";
import { SettingsCard, SettingsNotice } from "@/components/settings-card";
import { knownUiText, uiText, type MessageKey } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import { providerFormError } from "@/lib/storage-provider-form";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { AlertTriangle } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { vaultConfigOptions, useVaultConfigCommand } from "@/lib/queries/settings-config";
import { storageProvidersOptions, storageReadDenied } from "@/lib/queries/settings-storage";
import {
  useStorageRootEnrollment,
  type ReviewedStorageRoot,
} from "@/lib/queries/settings-storage-root";
import { captureEditingBase } from "@/lib/api/editing";
import type { EditingBase } from "@/types/editing";
import { getSessionVersion } from "@/lib/session-transport";
import { onAuthChange } from "@/lib/auth-store";
import { parseApiError, userMessage, type ApiError } from "@/lib/errors";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { StorageProviderFields } from "@/components/storage-provider-fields";
import { providerFields } from "@/lib/storage-provider-form";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { ImportCopyWarning } from "@/components/import-copy-warning";
import type {
  StorageHealthRead,
  StorageProvider,
  StorageRootRole,
  VaultConfigRead,
  VaultConfigUpdate,
} from "@/types";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { toast } from "@/lib/toast";
import { Localized } from "@/components/ui/localized";
import "./storage-config-card.css";
import {
  defaultProviderValues,
  StorageProviderPicker,
  StorageProviderSummary,
  type ProviderValues,
} from "@/components/storage-provider-picker";

type SaveState = "idle" | "saving" | "saved" | "error";
type StorageFormFailure =
  | { kind: "message"; key: MessageKey }
  | { kind: "validation"; provider: StorageProvider; values: ProviderValues; stored: string[] }
  | { kind: "request"; error: ApiError };

function storageFormMessage(failure: StorageFormFailure | null): string | null {
  switch (failure?.kind) {
    case "message":
      return uiText(failure.key);
    case "validation":
      return providerFormError(failure.provider, failure.values, "vault", failure.stored);
    case "request":
      return userMessage(failure.error);
    default:
      return null;
  }
}

interface StorageDraft {
  providerId: string;
  values: ProviderValues;
  base: EditingBase;
  snapshot: ProviderValues;
}
type StorageReview =
  | { phase: "idle" }
  | { phase: "required" | "loading"; problem: "conflict" | "unconfirmed" }
  | { phase: "ready"; problem: "conflict" | "unconfirmed"; snapshot: VaultConfigRead };

export function StorageConfigCard({
  storageHealth,
  migrationManaged = false,
}: {
  storageHealth?: StorageHealthRead | null;
  migrationManaged?: boolean;
}) {
  useUiLocale();
  const { user } = useAuth();
  const { t } = useI18n();
  const [session] = useState(getSessionVersion);
  const [retired, setRetired] = useState(false);
  const mounted = useRef(true);
  const enabled = !retired && !!user?.is_superuser;
  const current = () => mounted.current && session === getSessionVersion();
  const configuration = useQuery({ ...vaultConfigOptions(), enabled, retry: false });
  const catalogue = useQuery({ ...storageProvidersOptions(), enabled });
  const readError = configuration.error ?? catalogue.error;
  const denied = !enabled || storageReadDenied(parseApiError(readError));
  const cfg = denied ? undefined : configuration.data;
  const providers = denied || catalogue.isError ? [] : (catalogue.data ?? []);
  const loading = enabled && (configuration.isPending || catalogue.isPending);
  const [draft, setDraft] = useState<StorageDraft | null>(null);
  const [review, setReview] = useState<StorageReview>({ phase: "idle" });
  const draftRef = useRef(draft);
  useLayoutEffect(() => {
    draftRef.current = draft;
  }, [draft]);
  const providerId =
    draft?.providerId ??
    (cfg?.storage_provider || (cfg?.storage_backend === "s3" ? "s3" : "local"));
  const providerValues: ProviderValues = {};
  if (draft) Object.assign(providerValues, draft.snapshot, draft.values);
  else if (cfg && providerId === cfg.storage_provider)
    Object.assign(providerValues, cfg.storage_provider_config);
  else if (cfg?.storage_provider === "" && cfg.storage_backend === "s3") {
    // Older installations expose native S3 through these explicit wire fields.
    Object.assign(providerValues, {
      bucket: cfg.s3_bucket,
      endpoint_url: cfg.s3_endpoint_url,
      region: cfg.s3_region,
    });
  }
  const [saveState, setSaveState] = useState<SaveState>("idle");
  const [failure, setFailure] = useState<StorageFormFailure | null>(null);
  const errorMsg = storageFormMessage(failure);
  const [enrollment, setEnrollment] = useState<ReviewedStorageRoot | null>(null);
  if (denied && enrollment) setEnrollment(null);
  const enrollRole = enrollment?.role ?? null;
  const enrollmentCommand = useStorageRootEnrollment();
  const enrolling = enrollmentCommand.pending;
  const configCommand = useVaultConfigCommand();
  const canEdit = enabled && !!cfg && !readError;
  useEffect(() => {
    mounted.current = true;
    const release = onAuthChange(() => {
      setRetired(true);
      setDraft(null);
      setReview({ phase: "idle" });
      setEnrollment(null);
      setSaveState("idle");
      setFailure(null);
    });
    return () => {
      mounted.current = false;
      release();
    };
  }, []);
  function editField(name: string, value: ProviderValues[string]) {
    if (!cfg) return;
    setDraft((previous) => ({
      providerId,
      base: previous?.base ?? captureEditingBase(cfg),
      snapshot: previous?.snapshot ?? { ...providerValues },
      values: { ...previous?.values, [name]: value },
    }));
    setSaveState("idle");
    setFailure(null);
  }
  async function save(reviewed?: VaultConfigRead) {
    if (
      !canEdit ||
      !cfg ||
      !current() ||
      configCommand.isPending ||
      (review.phase !== "idle" && !reviewed)
    )
      return;
    setSaveState("saving");
    setFailure(null);
    const submitted = draft;
    // A reviewed retry keeps explicit edits while adopting untouched current fields.
    const writeValues: ProviderValues =
      reviewed && providerId === reviewed.storage_provider
        ? { ...reviewed.storage_provider_config, ...draft?.values }
        : providerValues;
    try {
      const selected = providers.find((provider) => provider.id === providerId);
      if (!selected || !selected.available || !selected.selectable) {
        setSaveState("error");
        setFailure({ kind: "message", key: "settings.storageReadFailed" });
        return;
      }
      const stored = Array.isArray(writeValues.secret_fields_set)
        ? writeValues.secret_fields_set
        : [];
      const values = Object.fromEntries(
        Object.entries(writeValues).filter(([, value]) => value !== ""),
      );
      if (providerFormError(selected, values, "vault", stored)) {
        setSaveState("error");
        setFailure({ kind: "validation", provider: selected, values, stored });
        return;
      }
      const body: VaultConfigUpdate = {
        storage_provider: providerId,
        storage_provider_config: {
          provider: providerId,
          ...Object.fromEntries(
            Object.entries(writeValues).filter(
              ([name, value]) => name !== "secret_fields_set" && value !== "",
            ),
          ),
        },
      };
      const receipt = await configCommand.mutateAsync({
        session,
        payload: body,
        base: reviewed ? captureEditingBase(reviewed) : (draft?.base ?? captureEditingBase(cfg)),
      });
      if (!current()) return;
      setSaveState(draftRef.current === submitted ? "saved" : "idle");
      setReview({ phase: "idle" });
      setDraft((latest) => {
        if (latest === submitted) return null;
        if (!latest) return latest;
        return {
          ...latest,
          base: captureEditingBase(receipt),
          snapshot:
            latest.providerId === receipt.storage_provider
              ? { ...receipt.storage_provider_config }
              : latest.snapshot,
          values: Object.fromEntries(
            Object.entries(latest.values).filter(
              ([name, value]) =>
                latest.providerId !== providerId || value !== submitted?.values[name],
            ),
          ),
        };
      });
    } catch (error) {
      if (current()) {
        setSaveState("error");
        const failure = parseApiError(error);
        const { status } = failure;
        if (status === 412 || status === 428 || status === 0 || status >= 500)
          setReview({
            phase: "required",
            problem: status === 412 || status === 428 ? "conflict" : "unconfirmed",
          });
        setFailure(
          failure.code === "stored_provider_configuration_invalid"
            ? { kind: "message", key: "settings.storageProviderUnreadableSave" }
            : { kind: "request", error: failure },
        );
      }
    }
  }

  async function reviewStorage() {
    if (
      !current() ||
      !enabled ||
      configCommand.isPending ||
      review.phase === "idle" ||
      review.phase === "loading"
    )
      return;
    const problem = review.problem;
    setReview({ phase: "loading", problem });
    setFailure(null);
    try {
      const result = await configuration.refetch({ throwOnError: true });
      if (!result.data) throw new Error("Configuration review has no data");
      if (current()) setReview({ phase: "ready", problem, snapshot: result.data });
    } catch (error) {
      if (current()) {
        setReview({ phase: "required", problem });
        setFailure({ kind: "request", error: parseApiError(error) });
      }
    }
  }
  if (loading) {
    return (
      <Localized>
        <SettingsCard
          title={t("settings.currentStorage")}
          description={t("Where PrintStash keeps your Vault files.")}
        >
          <div role="status" aria-label={t("settings.currentStorage")} className="space-y-4 py-4">
            <Skeleton className="h-5 w-48" />
            <Skeleton className="h-4 w-3/4" />
            <div className="grid gap-3 sm:grid-cols-2">
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
            </div>
            <span className="sr-only">{uiText("Loading...")}</span>
          </div>
        </SettingsCard>
      </Localized>
    );
  }

  const rootBindings = storageHealth?.diagnostics?.root_bindings ?? {};
  const rootCandidates: Array<[StorageRootRole, string | undefined]> = [
    ["data", cfg?.data_dir],
    ["thumb", cfg?.thumb_dir],
  ];
  const markerMissing = rootCandidates.filter(
    ([role, path]) => path && rootBindings[role] === "binding_missing",
  );
  const blocked = storageHealth?.write_state === "blocked";
  const enrollableRoots = blocked ? [] : markerMissing;
  const invalidRoots = rootCandidates.filter(
    ([role, path]) =>
      path && ["binding_mismatch", "binding_invalid", "missing"].includes(rootBindings[role] ?? ""),
  );
  if (blocked) invalidRoots.push(...markerMissing);

  const currentProvider = providers.find((provider) => provider.id === providerId);
  const locationFields = currentProvider
    ? providerFields(currentProvider).flatMap((field) => {
        if (field.secret || (currentProvider.category === "this_machine" && field.name === "root"))
          return [];
        const value =
          providerValues[field.name] ||
          (currentProvider.category === "this_machine" && field.name === "data_dir"
            ? cfg?.data_dir
            : currentProvider.category === "this_machine" && field.name === "thumb_dir"
              ? cfg?.thumb_dir
              : undefined);
        return value ? [{ name: field.name, label: field.label, value: String(value) }] : [];
      })
    : [];
  const credentialFields = currentProvider
    ? providerFields(currentProvider).filter((field) => field.secret)
    : [];

  async function confirmEnrollRoot() {
    if (!enrollment || !current() || !canEdit || enrolling) return;
    try {
      await enrollmentCommand.enroll(enrollment);
      if (current()) {
        toast.success(t("settings.storageEnrollSuccess"));
        setEnrollment(null);
      }
    } catch (error) {
      if (current()) {
        if (parseApiError(error).code === "storage_review_changed") {
          setSaveState("error");
          setFailure({ kind: "message", key: "settings.storageReviewChanged" });
          setEnrollment(null);
        } else toast.error(error);
      }
    }
  }

  return (
    <Localized>
      <SettingsCard
        title={t("settings.currentStorage")}
        description={t("Where PrintStash keeps your Vault files.")}
      >
        <div className="space-y-4 py-2">
          {readError && enabled && (
            <div role="alert" className="space-y-2 text-sm text-destructive">
              <p>{t("settings.storageReadFailed")}</p>
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  void configuration.refetch();
                  void catalogue.refetch();
                }}
              >
                {t("settings.storageRetry")}
              </Button>
            </div>
          )}
          {!denied && review.phase !== "idle" && (
            <div role="alert" className="space-y-3 text-sm">
              <p>
                {uiText(
                  review.problem === "conflict"
                    ? "library.editConflict"
                    : "library.saveUnconfirmed",
                )}
              </p>
              <Button
                size="sm"
                variant="outline"
                disabled={configCommand.isPending || review.phase === "loading"}
                onClick={() => void reviewStorage()}
              >
                {uiText("library.reviewLatest")}
              </Button>
              {review.phase === "ready" && (
                <section aria-label={uiText("library.latestVersion")} className="space-y-3">
                  <h3 className="font-semibold">{uiText("library.latestVersion")}</h3>
                  <p>
                    {knownUiText(
                      providers.find((provider) => provider.id === review.snapshot.storage_provider)
                        ?.label ?? review.snapshot.storage_provider,
                    )}
                  </p>
                  <dl className="grid gap-2">
                    {providers
                      .filter((provider) => provider.id === review.snapshot.storage_provider)
                      .flatMap((provider) => providerFields(provider))
                      .map((field) => {
                        const stored = review.snapshot.storage_provider_config.secret_fields_set;
                        const value = field.secret
                          ? Array.isArray(stored) && stored.includes(field.name)
                            ? uiText("Configured — enter to replace")
                            : uiText("None")
                          : String(review.snapshot.storage_provider_config[field.name] ?? "");
                        return (
                          <div key={field.name}>
                            <dt className="text-muted-foreground">{knownUiText(field.label)}</dt>
                            <dd>{value}</dd>
                          </div>
                        );
                      })}
                  </dl>
                  <div className="flex flex-wrap gap-2">
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={!canEdit || configCommand.isPending}
                      onClick={() => {
                        setDraft(null);
                        setReview({ phase: "idle" });
                        setFailure(null);
                        setSaveState("idle");
                      }}
                    >
                      {uiText("library.useLatest")}
                    </Button>
                    <Button
                      size="sm"
                      disabled={!canEdit || configCommand.isPending}
                      onClick={() => void save(review.snapshot)}
                    >
                      {uiText("library.retryDraft")}
                    </Button>
                  </div>
                </section>
              )}
            </div>
          )}
          {errorMsg && (
            <p role="alert" className="text-sm text-destructive">
              {errorMsg}
            </p>
          )}
          {draft &&
            cfg &&
            (draft.base.edit_epoch !== cfg.edit_epoch ||
              draft.base.edit_version !== cfg.edit_version) && (
              <div className="space-y-2 text-sm">
                <p>{t("settings.storageReviewChanged")}</p>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    setDraft(null);
                    setSaveState("idle");
                    setFailure(null);
                  }}
                >
                  {t("settings.storageDiscardDraft")}
                </Button>
              </div>
            )}

          {cfg?.storage_provider_unreadable && (
            <div
              role="alert"
              className="flex items-start gap-3 rounded-lg border border-border bg-card p-3"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden />
              <div>
                <p className="text-sm font-semibold text-foreground">
                  {t("settings.storageProviderUnreadableTitle")}
                </p>
                <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
                  {t("settings.storageProviderUnreadableDescription")}
                </p>
              </div>
            </div>
          )}
          {storageHealth && !storageHealth.ok && (
            <div
              role="alert"
              className="flex items-start gap-3 rounded-lg border border-border bg-card p-3"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden />
              <div>
                <p className="text-sm font-semibold text-foreground">
                  {t("settings.storageWarningTitle")}
                </p>
                <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
                  {t("settings.storageUnavailableDescription")}
                </p>
              </div>
            </div>
          )}
          {storageHealth?.write_state === "restart_pending" && (
            <SettingsNotice tone="warning" role="status" title={t("storageWrites.restartTitle")}>
              <p>{t("storageWrites.restart")}</p>
            </SettingsNotice>
          )}
          <ImportCopyWarning storageHealth={storageHealth} />
          {invalidRoots.length > 0 && (
            <div role="alert" className="space-y-2 rounded-lg border border-border bg-card p-3">
              <p className="text-sm font-semibold text-foreground">
                {t("settings.storageRootIdentityTitle")}
              </p>
              <p className="text-xs leading-relaxed text-muted-foreground">
                {t("settings.storageRootIdentityDescription")}
              </p>
              {invalidRoots.map(([role, path]) => (
                <p key={role} className="font-mono text-xs text-foreground">
                  {t("settings.storageRootLocation", {
                    role: role === "data" ? "Data" : "Thumbnail",
                    path: path ?? "",
                    status: rootBindings[role] ?? "invalid",
                  })}
                </p>
              ))}
            </div>
          )}
          {enrollableRoots.length > 0 && (
            <div className="space-y-3 rounded-lg border border-border bg-card p-3">
              <div>
                <p className="text-sm font-semibold text-foreground">
                  {t("settings.storageEnrollTitle")}
                </p>
                <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
                  {t("settings.storageEnrollDescription")}
                </p>
              </div>
              <div className="space-y-2">
                {enrollableRoots.map(([role, path]) => (
                  <div
                    key={role}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border px-3 py-2"
                  >
                    <span className="font-mono text-xs text-foreground">
                      {t("settings.storageRootPath", {
                        role: role === "data" ? "Data" : "Thumbnail",
                        path: path ?? "",
                      })}
                    </span>
                    <button
                      type="button"
                      className={SETTINGS_BUTTON}
                      onClick={() => {
                        if (path) setEnrollment({ role, path });
                      }}
                      disabled={!canEdit || enrolling}
                    >
                      {t("settings.storageEnrollAction")}
                    </button>
                  </div>
                ))}
              </div>
            </div>
          )}
          {migrationManaged ? (
            <div className="space-y-4">
              {currentProvider && (
                <>
                  <dl className="settings-storage-summary">
                    <div className="settings-storage-fact">
                      <dt>
                        {t("Provider")}
                        <span className="settings-row-hint">
                          {knownUiText(currentProvider.description)}
                        </span>
                      </dt>
                      <dd className="is-text">{knownUiText(currentProvider.label)}</dd>
                    </div>
                    {cfg?.storage_tier && (
                      <div className="settings-storage-fact">
                        <dt>
                          {t("Storage safety")}
                          {currentProvider.expected_tier !== "guarded" &&
                            cfg.storage_tier === currentProvider.expected_tier && (
                              <span className="settings-row-hint">
                                {knownUiText(currentProvider.expected_tier_note)}
                              </span>
                            )}
                        </dt>
                        <dd className="is-text">
                          <Badge
                            variant="outline"
                            className={
                              cfg.storage_tier === "verified"
                                ? "border-success/30 bg-success/15 text-success"
                                : "border-warning/30 bg-warning/15 text-warning"
                            }
                          >
                            {knownUiText(cfg.storage_tier)}
                          </Badge>
                        </dd>
                      </div>
                    )}
                    {locationFields.map((field) => (
                      <div key={field.name} className="settings-storage-location">
                        <dt>{knownUiText(field.label)}</dt>
                        <dd>{field.value}</dd>
                      </div>
                    ))}
                  </dl>
                  {currentProvider.expected_tier === "guarded" && (
                    <StorageProviderSummary provider={currentProvider} />
                  )}
                </>
              )}
              {currentProvider && credentialFields.length > 0 && (
                <StorageProviderFields
                  provider={{
                    ...currentProvider,
                    fields: credentialFields,
                    fields_by_use: { vault: credentialFields },
                  }}
                  values={providerValues}
                  disabled={!canEdit}
                  storedSecrets={
                    Array.isArray(providerValues.secret_fields_set)
                      ? providerValues.secret_fields_set
                      : []
                  }
                  onChange={editField}
                />
              )}
            </div>
          ) : (
            <>
              <StorageProviderPicker
                providers={providers}
                providerId={providerId}
                values={providerValues}
                disabled={!canEdit}
                onProviderChange={(provider) => {
                  if (cfg)
                    setDraft((previous) => ({
                      providerId: provider.id,
                      values: defaultProviderValues(provider),
                      snapshot: {},
                      base: previous?.base ?? captureEditingBase(cfg),
                    }));
                  setSaveState("idle");
                  setFailure(null);
                }}
                onValueChange={editField}
              />
              <p className="text-3xs text-muted-foreground">
                {uiText(
                  "Provider changes require an application restart. Storage risk acknowledgement remains environment-only.",
                )}
              </p>
            </>
          )}

          {/* Save row */}
          {canEdit && (!migrationManaged || credentialFields.length > 0) && (
            <div className="flex items-center gap-3 pt-2">
              <button
                type="button"
                onClick={() => void save()}
                disabled={configCommand.isPending || review.phase !== "idle"}
                className={SETTINGS_BUTTON_PRIMARY}
              >
                {saveState === "saving" ? uiText("Saving...") : uiText("Save configuration")}
              </button>

              {saveState === "saved" && <span className="settings-status">{uiText("Saved")}</span>}
            </div>
          )}

          {!user?.is_superuser && (
            <p className="text-xs text-muted-foreground italic">
              {user
                ? t("settings.storageAdministratorRequired")
                : uiText("Sign in to modify configuration.")}
            </p>
          )}
        </div>
        <ConfirmModal
          variant="default"
          open={enrollment !== null && !denied}
          onClose={() => {
            if (!enrolling) setEnrollment(null);
          }}
          onConfirm={() => void confirmEnrollRoot()}
          busy={enrolling}
          title={t("settings.storageEnrollConfirmTitle", {
            role: enrollRole === "data" ? "data" : "thumbnail",
          })}
          description={t("settings.storageEnrollConfirmDescription", {
            role: enrollRole === "data" ? "data" : "thumbnail",
            path: enrollment?.path ?? "",
          })}
          confirmLabel={t("settings.storageEnrollConfirmAction")}
        />
      </SettingsCard>
    </Localized>
  );
}
