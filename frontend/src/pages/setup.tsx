import { storageOperationMessage } from "@/lib/storage-operations";
import { useUiLocale } from "@/lib/i18n";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  setupEntryOptions,
  checkSetupEntry,
  completeSetupEntry,
  type SetupEntryApi,
} from "@/features/setup/entry";
import { SetupFailureModelChoice } from "@/features/printers/failure-alerts";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { AlertTriangle, CheckCircle2 } from "lucide-react";
import { useRouter } from "@/lib/navigation";
import {
  beginSetup,
  checkSetupStorage,
  completeSetup,
  getSetupStatus,
  getStorageProviders,
} from "@/lib/api";
import {
  defaultProviderValues,
  StorageProviderPicker,
  storageChoiceLabel,
  type ProviderValues,
} from "@/components/storage-provider-picker";
import { PasswordToggle } from "@/components/ui/password-toggle";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  authFieldError,
  authFieldHelp,
  authFieldInput,
  authFieldLabel,
} from "@/components/auth-field-classes";
import { useAuth } from "@/lib/auth-context";
import { resetTasksForNewSetup } from "@/lib/task-center";
import { useI18n } from "@/lib/i18n";
import type { MessageKey } from "@/lib/locale";
import { SetupFrame, type SetupStep } from "@/components/setup-frame";
import { PreviewAppearance } from "@/components/preview-appearance";
import { SetupReview } from "@/components/setup-review";
import { SetupUnavailable } from "@/components/setup-unavailable";
import {
  TelemetrySamplingFields,
  TelemetryUnavailableNotice,
} from "@/components/telemetry-sampling";
import { setupErrorFields, setupErrorMessage, setupStorageBody } from "@/lib/setup-storage";
import { providerFormError } from "@/lib/storage-provider-form";
import { formatBytes } from "@/lib/format";
import type { SetupStorageCheck } from "@/types";
import type {
  PreviewAppearance as Appearance,
  PreviewMode,
  SetupTelemetrySampling,
} from "@/types/config";

const LIVE_DEPS: SetupEntryApi = {
  getSetupStatus,
  getStorageProviders,
  beginSetup,
  checkSetupStorage,
  completeSetup,
};
type AccountField = "username" | "password" | "confirm" | "email";
const ACCOUNT_FIELDS = ["username", "email", "password", "confirm"] as const;
const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const DEFAULT_APPEARANCE: Appearance = { preview_look: "sky", preview_floor_grid: true };
const STEPS = ["account", "storage", "appearance", "telemetry", "failures", "review"] as const;
const HEADING = {
  account: "setup.accountHeading",
  storage: "setup.files",
  appearance: "setup.customizePreviews",
  telemetry: "setup.telemetry",
  failures: "failureAlerts.watch",
  review: "setup.summary",
} as const satisfies Record<SetupStep, MessageKey>;
// The server's default, shown only if the status omits the deployment's own.
const DEFAULT_TELEMETRY: SetupTelemetrySampling = { enabled: false, interval: "30s" };

/** Every account rule that fails, in form order, so all of them are reported at once. */
function invalidAccountFields(account: Record<AccountField, string>): AccountField[] {
  return ACCOUNT_FIELDS.filter((field) => {
    if (field === "username") return account.username.trim().length < 3;
    if (field === "password") return account.password.length < 8;
    if (field === "confirm") return account.password !== account.confirm;
    return account.email !== "" && !EMAIL_PATTERN.test(account.email);
  });
}

export default function SetupPage({ deps = LIVE_DEPS }: { deps?: SetupEntryApi }) {
  const [port, setPort] = useState({ deps, generation: 0 });
  if (port.deps !== deps) setPort({ deps, generation: port.generation + 1 });
  return <SetupEntry key={port.generation} deps={deps} />;
}

function SetupEntry({ deps }: { deps: SetupEntryApi }) {
  useUiLocale();
  const router = useRouter();
  const { establishVerifiedSession } = useAuth();
  const { t } = useI18n();
  const entry = useId();
  const client = useQueryClient();
  const [bootAttempt, setBootAttempt] = useState(0);
  const bootstrapOptions = setupEntryOptions(deps, entry, bootAttempt);
  const bootstrap = useQuery(bootstrapOptions);
  const status = bootstrap.data?.status ?? null;
  const existing = bootstrap.data?.kind === "configured";
  const providers = bootstrap.data?.kind === "ready" ? bootstrap.data.providers : [];
  const [step, setStep] = useState<SetupStep>("account");
  const failureModel = status?.failure_model;
  const steps: readonly SetupStep[] = failureModel
    ? STEPS
    : STEPS.filter((name) => name !== "failures");
  const position = steps.indexOf(step);
  const [account, setAccount] = useState({ username: "", password: "", confirm: "", email: "" });
  const [appearanceDraft, setAppearanceDraft] = useState<Appearance | null>(null);
  const appearance = appearanceDraft ?? status?.preview_appearance ?? DEFAULT_APPEARANCE;
  const [previewModeDraft, setPreviewModeDraft] = useState<PreviewMode | null>(null);
  const previewMode = previewModeDraft ?? status?.preview_mode ?? "single";
  const [telemetryDraft, setTelemetryDraft] = useState<SetupTelemetrySampling | null>(null);
  const telemetry: SetupTelemetrySampling =
    telemetryDraft ??
    (status?.telemetry_sampling && {
      enabled: status.telemetry_sampling.enabled,
      interval: status.telemetry_sampling.interval,
    }) ??
    DEFAULT_TELEMETRY;
  const [watchPrints, setWatchPrints] = useState(false);
  const [visiblePasswords, setVisiblePasswords] = useState({ password: false, confirm: false });
  const initialStorage = useMemo(() => {
    const state = bootstrap.data;
    if (!state || state.kind !== "ready") return { providerId: "local", values: {} };
    const id = state.status.current_storage_provider ?? "local";
    const provider = state.providers.find((item) => item.id === id);
    const values = provider ? defaultProviderValues(provider) : {};
    if (id === "local") {
      values.data_dir = state.status.current_data_dir ?? state.status.default_data_dir ?? "";
      values.thumb_dir = state.status.current_thumb_dir ?? state.status.default_thumb_dir ?? "";
    }
    Object.assign(values, state.status.current_storage_provider_config);
    return { providerId: id, values };
  }, [bootstrap.data]);
  const [storageDraft, setStorageDraft] = useState<{
    providerId: string;
    values: ProviderValues;
  } | null>(null);
  const { providerId, values } = storageDraft ?? initialStorage;
  const [check, setCheck] = useState<SetupStorageCheck | null>(null);
  const [checkedDraft, setCheckedDraft] = useState("");
  const [operation, setOperation] = useState<"check" | "create" | null>(null);
  const busy = operation !== null;
  const [error, setError] = useState("");
  // Folder fields the last failed storage check named; cleared with its message.
  const [failedFields, setFailedFields] = useState<readonly string[]>([]);
  const [fieldErrors, setFieldErrors] = useState<readonly AccountField[]>([]);
  // Continue on the storage step runs the check and advances once it reports ready.
  const [advanceWhenChecked, setAdvanceWhenChecked] = useState(false);
  const view = useRef<AbortController | null>(null);
  const command = useRef(false);
  const form = useRef<HTMLFormElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus();
  }, [step]);

  function describeError(error: Error): string {
    return setupErrorMessage(error, t);
  }

  useEffect(() => {
    const controller = new AbortController();
    view.current = controller;
    return () => controller.abort(new DOMException("setup_entry_disposed", "AbortError"));
  }, []);

  function next() {
    const invalid = invalidAccountFields(account);
    setFieldErrors(invalid);
    if (invalid.length > 0) {
      form.current?.querySelector<HTMLInputElement>(`#setup-${invalid[0]}`)?.focus();
      return;
    }
    setStep("storage");
    setError("");
  }
  function storageBody() {
    return setupStorageBody(providerId, values);
  }
  async function checkStorage() {
    const controller = view.current;
    if (!controller || controller.signal.aborted || command.current) return;
    const version = getSessionVersion();
    const provider = providers.find((item) => item.id === providerId);
    const invalid = !provider?.selectable
      ? provider?.disabled_reason
        ? storageOperationMessage(provider.disabled_reason, t)
        : t("setup.providerUnavailable")
      : providerFormError(provider, values);
    if (invalid) {
      setCheck(null);
      setError(invalid);
      return;
    }
    command.current = true;
    setOperation("check");
    setError("");
    setFailedFields([]);
    setCheck(null);
    try {
      const draft = storageBody();
      setCheckedDraft(JSON.stringify(draft));
      const checked = await checkSetupEntry(deps, draft, controller.signal);
      requireSessionVersion(version);
      if (!controller.signal.aborted) setCheck(checked);
    } catch (error) {
      if (!controller.signal.aborted && version === getSessionVersion()) {
        const failure = error instanceof Error ? error : new Error();
        setError(describeError(failure));
        setFailedFields(setupErrorFields(failure));
      }
    } finally {
      command.current = false;
      if (!controller.signal.aborted) setOperation(null);
    }
  }
  async function submit() {
    const controller = view.current;
    if (
      !controller ||
      controller.signal.aborted ||
      command.current ||
      busy ||
      !check?.ready ||
      checkedDraft !== JSON.stringify(storageBody())
    )
      return;
    const version = getSessionVersion();
    const body = {
      ...storageBody(),
      username: account.username.trim(),
      password: account.password,
      email: account.email.trim() || undefined,
      preview_appearance: appearanceDraft ?? undefined,
      preview_mode: previewModeDraft ?? undefined,
      telemetry_sampling: telemetryDraft ?? undefined,
      watch_prints: watchPrints || undefined,
    };
    command.current = true;
    setOperation("create");
    setError("");
    try {
      const completion = await completeSetupEntry(deps, body, controller.signal);
      requireSessionVersion(version);
      if (controller.signal.aborted) return;
      resetTasksForNewSetup();
      if (completion.kind === "configured") {
        client.setQueryData(bootstrapOptions.queryKey, {
          kind: "configured",
          status: completion.status,
        });
        return;
      }
      const result = completion.response;
      // Setup creates the administrator and issues the session cookie together.
      establishVerifiedSession({
        id: result.user_id,
        username: result.username,
        email: body.email ?? null,
        is_superuser: true,
      });
      setAccount({ username: "", password: "", confirm: "", email: "" });
      router.replace("/getting-started");
    } catch (error) {
      if (!controller.signal.aborted && version === getSessionVersion())
        setError(describeError(error instanceof Error ? error : new Error()));
    } finally {
      command.current = false;
      if (!controller.signal.aborted) setOperation(null);
    }
  }
  const currentCheck = checkedDraft === JSON.stringify(storageBody()) ? check : null;
  // The check started by Continue has settled: advance only on a ready result for
  // the values still on screen; anything else leaves its message in place.
  if (advanceWhenChecked && operation === null) {
    setAdvanceWhenChecked(false);
    if (currentCheck?.ready) setStep("appearance");
  }
  const selectedProvider = providers.find((provider) => provider.id === providerId);
  const filesFree = currentCheck?.checks.find((item) => item.code === "data_writable")?.free_bytes;
  const errors = {
    username: t("setup.badUsername"),
    password: t("setup.badPassword"),
    confirm: t("setup.mismatch"),
    email: t("setup.badEmail"),
  };
  const formId = `setup-form-${entry}`;
  const retry = () => setBootAttempt((n) => n + 1);

  let actions;
  if (existing) {
    actions = (
      <Button className="ml-auto" onClick={() => router.replace("/login")}>
        {t("setup.login")}
      </Button>
    );
  } else if (!status) {
    actions = bootstrap.error && (
      <Button variant="outline" className="ml-auto" onClick={retry}>
        {t("setup.retry")}
      </Button>
    );
  } else if (status.setup_available) {
    actions = (
      <>
        {step !== "account" && (
          <Button
            type="button"
            variant="outline"
            disabled={busy}
            onClick={() => setStep(steps[position - 1] ?? "account")}
          >
            {t("setup.back")}
          </Button>
        )}
        <Button type="submit" form={formId} className="ml-auto" loading={busy}>
          {t(step === "review" ? "setup.create" : "setup.next")}
        </Button>
      </>
    );
  }

  return (
    <SetupFrame
      progress={bootstrap.data?.kind === "ready" ? { steps, current: step } : undefined}
      actions={actions}
    >
      {bootstrap.data?.kind !== "ready" && (
        <h1 className="mb-3 text-xl font-semibold tracking-tight">{t("setup.welcome")}</h1>
      )}
      {existing ? (
        <p role="status" className="text-sm text-muted-foreground">
          {t("setup.exists")}
        </p>
      ) : !status ? (
        <p role="status" className="text-sm text-muted-foreground">
          {bootstrap.error ? t("setup.failed") : t("setup.loading")}
        </p>
      ) : !status.setup_available ? (
        <SetupUnavailable
          reason={status.unavailable_reason ?? "disabled"}
          host={status.observed_host ?? window.location.hostname}
          variables={status.unavailable_variables ?? []}
          onRetry={retry}
        />
      ) : (
        <form
          id={formId}
          ref={form}
          noValidate
          className="space-y-5"
          onSubmit={(event) => {
            event.preventDefault();
            if (step === "account") next();
            else if (step === "review") void submit();
            else if (step === "storage" && !currentCheck?.ready) {
              setAdvanceWhenChecked(true);
              void checkStorage();
            } else setStep(steps[position + 1] ?? "review");
          }}
        >
          <div>
            <h1
              ref={heading}
              tabIndex={-1}
              className="text-xl font-semibold tracking-tight text-foreground focus-visible:outline-none"
            >
              {t(HEADING[step])}
            </h1>
            {step !== "review" && (
              <p className="mt-1.5 text-sm leading-relaxed text-muted-foreground">
                {step === "account"
                  ? t("setup.accountHelp")
                  : step === "storage"
                    ? `${t("setup.defaultHelp")} ${t("setup.existingHelp")}`
                    : step === "appearance"
                      ? t("setup.appearanceHelp")
                      : step === "telemetry"
                        ? t("setup.telemetryHelp")
                        : t("failureAlerts.watchHelp")}
              </p>
            )}
          </div>
          {step === "account" ? (
            <div className="grid gap-x-5 gap-y-4 sm:grid-cols-2">
              {ACCOUNT_FIELDS.map((field) => {
                const invalid = fieldErrors.includes(field);
                const secret = field === "password" || field === "confirm";
                const help =
                  field === "password"
                    ? t("setup.passwordHelp")
                    : field === "email"
                      ? t("setup.emailHelp")
                      : null;
                const described = invalid || help !== null;
                return (
                  <div key={field} className="min-w-0 space-y-1.5">
                    <label htmlFor={`setup-${field}`} className={authFieldLabel}>
                      {t(`setup.${field}`)}
                    </label>
                    <div className="relative">
                      <Input
                        id={`setup-${field}`}
                        value={account[field]}
                        autoFocus={field === "username"}
                        required={field !== "email"}
                        maxLength={field === "username" ? 128 : 256}
                        type={
                          secret
                            ? visiblePasswords[field]
                              ? "text"
                              : "password"
                            : field === "email"
                              ? "email"
                              : "text"
                        }
                        autoComplete={secret ? "new-password" : field}
                        aria-invalid={invalid}
                        aria-describedby={described ? `setup-${field}-help` : undefined}
                        className={secret ? `${authFieldInput} pr-10` : authFieldInput}
                        onChange={(event) => {
                          setAccount((current) => ({ ...current, [field]: event.target.value }));
                          if (invalid)
                            setFieldErrors((current) => current.filter((item) => item !== field));
                        }}
                      />
                      {secret && (
                        <PasswordToggle
                          visible={visiblePasswords[field]}
                          onToggle={() =>
                            setVisiblePasswords((current) => ({
                              ...current,
                              [field]: !current[field],
                            }))
                          }
                          label={t(
                            visiblePasswords[field] ? "setup.hideField" : "setup.showField",
                            { field: t(`setup.${field}`) },
                          )}
                          controls={`setup-${field}`}
                        />
                      )}
                    </div>
                    {described && (
                      <p
                        id={`setup-${field}-help`}
                        role={invalid ? "alert" : undefined}
                        className={invalid ? authFieldError : authFieldHelp}
                      >
                        {invalid ? errors[field] : help}
                      </p>
                    )}
                  </div>
                );
              })}
            </div>
          ) : step === "storage" ? (
            <>
              <StorageProviderPicker
                onboarding
                disabled={operation === "create"}
                providers={providers}
                providerId={providerId}
                values={values}
                invalidFields={failedFields}
                onProviderChange={(provider) => {
                  const defaults = defaultProviderValues(provider);
                  if (provider.id === "local") {
                    defaults.data_dir = status.current_data_dir ?? status.default_data_dir ?? "";
                    defaults.thumb_dir = status.current_thumb_dir ?? status.default_thumb_dir ?? "";
                  }
                  setStorageDraft({ providerId: provider.id, values: defaults });
                  setCheck(null);
                  setError("");
                  setFailedFields([]);
                }}
                onValueChange={(name, value) => {
                  setStorageDraft((current) => ({
                    providerId,
                    values: { ...(current?.values ?? values), [name]: value },
                  }));
                  setCheck(null);
                  setError("");
                  setFailedFields((current) => current.filter((field) => field !== name));
                }}
              />
              <div className="space-y-2">
                <p className="text-sm text-muted-foreground">{t("setup.checkFirst")}</p>
                <div role="status" aria-live="polite" className="text-sm">
                  {busy ? (
                    <p className="text-muted-foreground">
                      {t(operation === "check" ? "setup.checking" : "setup.creating")}
                    </p>
                  ) : error ? (
                    <div className="space-y-1.5">
                      <p className="flex items-center gap-1.5 font-medium text-warning">
                        <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden />
                        {t("setup.attention")}
                      </p>
                      <p role="alert" className="text-xs leading-relaxed text-foreground">
                        {error}
                      </p>
                    </div>
                  ) : currentCheck ? (
                    <div className="space-y-1.5">
                      <p
                        className={
                          currentCheck.ready
                            ? "flex items-center gap-1.5 font-medium text-success"
                            : "flex items-center gap-1.5 font-medium text-warning"
                        }
                      >
                        {currentCheck.ready ? (
                          <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden />
                        ) : (
                          <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden />
                        )}
                        {t(currentCheck.ready ? "setup.ready" : "setup.attention")}
                      </p>
                      {!currentCheck.ready && (
                        <p className="text-muted-foreground">{t("setup.remoteCheck")}</p>
                      )}
                      {currentCheck.checks.some((item) => item.free_bytes !== null) && (
                        <dl className="grid grid-cols-[8rem_minmax(0,1fr)] gap-x-3 gap-y-1">
                          {currentCheck.checks.map((item) =>
                            item.free_bytes === null ? null : (
                              <div key={item.code} className="contents">
                                <dt className="text-muted-foreground">
                                  {item.code === "data_writable"
                                    ? t("setup.files")
                                    : t("setup.previews")}
                                </dt>
                                <dd className="font-mono text-xs leading-5 text-foreground">
                                  {formatBytes(item.free_bytes)} {t("setup.availableSpace")}
                                </dd>
                              </div>
                            ),
                          )}
                        </dl>
                      )}
                    </div>
                  ) : null}
                </div>
              </div>
            </>
          ) : step === "appearance" ? (
            <PreviewAppearance
              firstRun
              layout="setup"
              value={appearance}
              onChange={setAppearanceDraft}
              views={{ value: previewMode, onChange: setPreviewModeDraft }}
            />
          ) : step === "telemetry" ? (
            <div className="space-y-3">
              {status.telemetry_sampling && (
                <TelemetryUnavailableNotice sampling={status.telemetry_sampling} />
              )}
              <TelemetrySamplingFields value={telemetry} onChange={setTelemetryDraft} />
            </div>
          ) : step === "failures" ? (
            failureModel && (
              <SetupFailureModelChoice
                model={failureModel}
                chosen={watchPrints}
                onChange={setWatchPrints}
              />
            )
          ) : (
            <SetupReview
              username={account.username.trim()}
              email={account.email.trim()}
              provider={selectedProvider ? storageChoiceLabel(selectedProvider) : providerId}
              files={values.data_dir ? String(values.data_dir) : undefined}
              previews={values.thumb_dir ? String(values.thumb_dir) : undefined}
              freeBytes={filesFree}
              appearance={appearance}
              previewMode={previewMode}
              telemetry={telemetry}
              watchPrints={failureModel && watchPrints}
              busy={busy}
              onEdit={setStep}
            />
          )}
          {error && step !== "storage" && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          {step === "review" && busy && (
            <p role="status" aria-live="polite" className="text-sm text-muted-foreground">
              {t("setup.creating")}
            </p>
          )}
        </form>
      )}
    </SetupFrame>
  );
}
