import { useState } from "react";
import { RefreshCw } from "lucide-react";
import { SettingsSwitch } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { SettingsCard } from "@/components/settings-card";
import { Input } from "@/components/ui/input";
import { Localized } from "@/components/ui/localized";
import { Skeleton } from "@/components/ui/skeleton";
import { TabBar } from "@/components/ui/tabs";
import {
  artifactCacheApi,
  type ArtifactCacheRead,
  type ArtifactCachePolicy,
} from "@/lib/api/artifact-cache";
import { useArtifactCache } from "@/lib/queries/settings-artifact-cache";
import { captureEditingBase } from "@/lib/api/editing";
import { parseApiError } from "@/lib/errors";
import type { EditingBase } from "@/types/editing";
import { formatBytes } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";

const SIZE_LIMITS = [
  { name: "max_bytes", labelKey: "Use at most" },
  { name: "headroom_bytes", labelKey: "Always leave free" },
] as const;

const LIMITS = [
  { name: "max_entries", labelKey: "Files to keep at most", min: 0 },
  { name: "max_fills", labelKey: "Downloads at once", min: 1 },
  {
    name: "fill_wait_seconds",
    labelKey: "Wait for a download already in progress (seconds)",
    min: 0,
  },
  {
    name: "verify_every_hits",
    labelKey: "Check a copy again every so many uses (0 turns it off)",
    min: 0,
  },
] as const;

type SizeName = (typeof SIZE_LIMITS)[number]["name"];
type SizeUnit = "MB" | "GB";
const MB = 1024 ** 2;
const GB = 1024 ** 3;

function sizeUnit(bytes: number): SizeUnit {
  return bytes >= GB ? "GB" : "MB";
}

function unitsForPolicy(policy: ArtifactCacheRead["policy"]) {
  return {
    max_bytes: sizeUnit(policy.max_bytes),
    headroom_bytes: sizeUnit(policy.headroom_bytes),
  };
}

function draftsForPolicy(policy: ArtifactCacheRead["policy"], units: Record<SizeName, SizeUnit>) {
  return {
    max_bytes: Number(
      (policy.max_bytes / (units.max_bytes === "GB" ? GB : MB)).toPrecision(4),
    ).toString(),
    headroom_bytes: Number(
      (policy.headroom_bytes / (units.headroom_bytes === "GB" ? GB : MB)).toPrecision(4),
    ).toString(),
  };
}

function readableCacheSize(bytes: number): string {
  if (bytes === 0) return "0 MB";
  if (bytes < MB) return "<1 MB";
  return formatBytes(bytes);
}

export function ArtifactCacheCard({ api = artifactCacheApi }: { api?: typeof artifactCacheApi }) {
  const locale = useUiLocale();
  const owner = useArtifactCache(api);
  const value = owner.query.data;
  const failed = owner.query.isError;
  const denied =
    owner.retired || (failed && [401, 403, 404].includes(parseApiError(owner.query.error).status));
  const [draft, setDraft] = useState<{
    base: EditingBase;
    original: ArtifactCachePolicy;
    policy: ArtifactCachePolicy;
  } | null>(null);
  const [review, setReview] = useState<
    | { phase: "idle" }
    | {
        phase: "required" | "loading";
        action: "save" | "reset";
        problem: "conflict" | "unconfirmed";
      }
    | {
        phase: "ready";
        action: "save" | "reset";
        problem: "conflict" | "unconfirmed";
        snapshot: ArtifactCacheRead;
      }
  >({ phase: "idle" });
  const [detailView, setDetailView] = useState<"overview" | "limits" | "activity">("overview");
  const policy = draft?.policy ?? value?.policy;
  const sizeUnits = policy
    ? unitsForPolicy(draft?.original ?? policy)
    : ({ max_bytes: "GB", headroom_bytes: "GB" } as const);
  const [localSizes, setLocalSizes] = useState<Record<SizeName, string> | null>(null);
  const sizeDrafts =
    localSizes ??
    (policy ? draftsForPolicy(policy, sizeUnits) : { max_bytes: "", headroom_bytes: "" });
  function setValue(next: ArtifactCacheRead) {
    if (!value) return;
    setDraft((current) => ({
      base: current?.base ?? captureEditingBase(value),
      original: current?.original ?? value.policy,
      policy: next.policy,
    }));
  }
  const usage = value?.usage ?? {};
  const labels = value?.labels ?? { representation: "artifact", backend: "unknown" };
  const health = value?.health ?? "unavailable";
  const pending = Boolean(usage.maintenance_running || usage.pending_eviction_bytes);
  const busy = owner.busy || failed || review.phase !== "idle";
  async function perform(kind: "save" | "reset" | "clear", revised?: ArtifactCacheRead) {
    if (!value || !policy) return;
    try {
      const base = captureEditingBase(revised ?? draft?.base ?? value);
      const keys: (keyof ArtifactCachePolicy)[] = [
        "enabled",
        "root",
        "max_bytes",
        "max_entries",
        "max_fills",
        "headroom_bytes",
        "verify_every_hits",
        "fill_wait_seconds",
      ];
      const submitted =
        revised && draft
          ? keys.reduce(
              (result, key) =>
                draft.original[key] === policy[key] ? result : { ...result, [key]: policy[key] },
              revised.policy,
            )
          : policy;
      await owner.execute(
        kind === "clear"
          ? { kind }
          : kind === "reset"
            ? { kind, base }
            : { kind, base, policy: submitted },
      );
      if (!owner.current()) return;
      if (kind !== "clear") {
        setDraft(null);
        setLocalSizes(null);
        setReview({ phase: "idle" });
      }
      toast.success(uiText("Settings for local copies saved."));
    } catch (error) {
      if (!owner.current()) return;
      const status = parseApiError(error).status;
      if (kind !== "clear" && ([0, 412, 428].includes(status) || status >= 500))
        setReview({
          phase: "required",
          action: kind,
          problem: status === 412 || status === 428 ? "conflict" : "unconfirmed",
        });
      toast.error(error);
    }
  }
  async function reviewCurrent() {
    if (review.phase === "idle") return;
    setReview({ ...review, phase: "loading" });
    const result = await owner.query.refetch();
    if (!owner.current()) return;
    setReview(
      result.isError || !result.data
        ? { ...review, phase: "required" }
        : { ...review, phase: "ready", snapshot: result.data },
    );
  }

  return (
    <Localized>
      <SettingsCard
        title={uiText("Local copies of remote files")}
        description={uiText(
          "Keeps recently used files from remote storage on this server, so previews, prints and downloads start sooner. The originals stay where they are.",
        )}
      >
        <div className="space-y-4 py-4">
          {(failed || denied) && (
            <div role="alert" className="space-y-2">
              <p>{uiText("These settings could not be loaded.")}</p>
              <Button
                size="sm"
                variant="outline"
                disabled={owner.busy}
                onClick={() => void owner.query.refetch()}
              >
                <RefreshCw className="h-4 w-4" aria-hidden />
                {uiText("Retry")}
              </Button>
            </div>
          )}
          {!failed && !value && (
            <div role="status" aria-label={uiText("Loading settings…")} className="space-y-5">
              <Skeleton className="h-10 w-64 max-w-full" />
              <Skeleton className="h-4 w-48 max-w-full" />
              <Skeleton className="h-10 w-72 max-w-full" />
              <div className="grid gap-4 sm:grid-cols-3">
                {[0, 1, 2].map((item) => (
                  <Skeleton key={item} className="h-16 w-full" />
                ))}
              </div>
              <span className="sr-only">{uiText("Loading settings…")}</span>
            </div>
          )}
          {!denied && review.phase !== "idle" && (
            <section role="alert" className="space-y-3 rounded border border-border p-4">
              <p>
                {uiText(
                  review.problem === "conflict"
                    ? "library.editConflict"
                    : "library.saveUnconfirmed",
                )}
              </p>
              <Button
                size="sm"
                disabled={owner.busy || review.phase === "loading"}
                onClick={() => void reviewCurrent()}
              >
                {uiText("Review current values")}
              </Button>
              {review.phase === "ready" && (
                <>
                  <dl aria-label={uiText("library.latestVersion")} className="space-y-1 text-sm">
                    {[
                      [
                        uiText("Keep local copies"),
                        uiText(review.snapshot.policy.enabled ? "Enabled" : "Disabled"),
                      ],
                      [
                        uiText("Folder for the copies (needs a restart)"),
                        review.snapshot.policy.root,
                      ],
                      ...SIZE_LIMITS.map(({ name, labelKey }) => [
                        uiText(labelKey),
                        readableCacheSize(review.snapshot.policy[name]),
                      ]),
                      ...LIMITS.map(({ name, labelKey }) => [
                        uiText(labelKey),
                        String(review.snapshot.policy[name]),
                      ]),
                    ].map(([label, content]) => (
                      <div key={label}>
                        <dt>{label}</dt>
                        <dd>{content}</dd>
                      </div>
                    ))}
                  </dl>
                  <Button
                    size="sm"
                    disabled={owner.busy}
                    onClick={() => {
                      setDraft({
                        base: captureEditingBase(review.snapshot),
                        original: review.snapshot.policy,
                        policy: review.snapshot.policy,
                      });
                      setLocalSizes(null);
                      setReview({ phase: "idle" });
                    }}
                  >
                    {uiText("Use current values")}
                  </Button>
                  <Button
                    size="sm"
                    disabled={
                      owner.busy ||
                      review.snapshot.edit_epoch !== (draft?.base ?? value)?.edit_epoch
                    }
                    onClick={() => void perform(review.action, review.snapshot)}
                  >
                    {uiText("Save revised changes")}
                  </Button>
                </>
              )}
            </section>
          )}
          {!denied && value && policy && (
            <form
              className="space-y-4"
              onSubmit={(event) => {
                event.preventDefault();
                void perform("save");
              }}
            >
              <div className="flex min-h-11 items-center justify-between gap-3 font-medium">
                <span>{uiText("Keep local copies")}</span>
                <SettingsSwitch
                  checked={policy.enabled}
                  disabled={busy}
                  label={uiText("Keep local copies")}
                  onChange={(checked) =>
                    setValue({ ...value, policy: { ...policy, enabled: checked === true } })
                  }
                />
              </div>
              <p className="text-sm tabular-nums text-muted-foreground">
                {readableCacheSize(usage.bytes ?? 0)} {uiText("cached")} · {usage.entries ?? 0}{" "}
                {uiText("files")}
                {(usage.leases ?? 0) > 0 && (
                  <>
                    {" "}
                    · {usage.leases} {uiText("in use now")}
                  </>
                )}
              </p>
              <div className="border-t border-border pt-4">
                <TabBar
                  variant="framed"
                  tabs={[
                    { key: "overview", label: uiText("Overview") },
                    { key: "limits", label: uiText("Limits") },
                    { key: "activity", label: uiText("Activity") },
                  ]}
                  active={detailView}
                  onChange={setDetailView}
                />
              </div>
              {detailView === "overview" && (
                <div
                  role="tabpanel"
                  aria-label={uiText("Overview")}
                  className="grid gap-3 text-sm sm:grid-cols-3"
                >
                  <p>
                    <span className="block text-muted-foreground">{uiText("Set in:")}</span>
                    {value.source === "database"
                      ? uiText("Saved settings")
                      : uiText("Server defaults")}
                  </p>
                  <p>
                    <span className="block text-muted-foreground">
                      {uiText("Served from local copies")}
                    </span>
                    {usage.hit_ratio_percent ?? 0}%
                  </p>
                  <p>
                    <span className="block text-muted-foreground">{uiText("Last checked:")}</span>
                    {usage.last_verification
                      ? new Date(usage.last_verification * 1000).toLocaleString(locale)
                      : uiText("No copy checked yet")}
                  </p>
                </div>
              )}
              {detailView === "limits" && (
                <div role="tabpanel" aria-label={uiText("Limits")} className="space-y-4">
                  <p className="text-sm text-muted-foreground">
                    {uiText("Set in:")}{" "}
                    {value.source === "database"
                      ? uiText("Saved settings")
                      : uiText("Server defaults")}
                    . {uiText("New limits apply right away. A new folder needs a restart.")}
                  </p>
                  <div className="grid gap-4 sm:grid-cols-2 2xl:grid-cols-3">
                    {SIZE_LIMITS.map(({ name, labelKey }) => (
                      <label className="space-y-1" key={name}>
                        <span className="block text-sm">{uiText(labelKey)}</span>
                        <div className="relative">
                          <Input
                            required
                            type="number"
                            min={0}
                            max={Math.floor(
                              Number.MAX_SAFE_INTEGER / (sizeUnits[name] === "GB" ? GB : MB),
                            )}
                            step="any"
                            value={sizeDrafts[name]}
                            disabled={busy}
                            aria-label={`${uiText(labelKey)} (${sizeUnits[name]})`}
                            className="pr-12"
                            onChange={(event) => {
                              const draft = event.target.value;
                              setLocalSizes({ ...sizeDrafts, [name]: draft });
                              const number = event.target.valueAsNumber;
                              if (Number.isFinite(number) && number >= 0) {
                                setValue({
                                  ...value,
                                  policy: {
                                    ...policy,
                                    [name]: Math.round(
                                      number * (sizeUnits[name] === "GB" ? GB : MB),
                                    ),
                                  },
                                });
                              }
                            }}
                          />
                          <span
                            aria-hidden="true"
                            className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-xs font-medium text-muted-foreground"
                          >
                            {sizeUnits[name]}
                          </span>
                        </div>
                      </label>
                    ))}
                    {LIMITS.map(({ name, labelKey, min }) => (
                      <label className="space-y-1" key={name}>
                        <span className="block text-sm">{uiText(labelKey)}</span>
                        <Input
                          required
                          type="number"
                          min={min}
                          step={1}
                          value={policy[name]}
                          disabled={busy}
                          onChange={(event) =>
                            setValue({
                              ...value,
                              policy: { ...policy, [name]: event.target.valueAsNumber },
                            })
                          }
                        />
                      </label>
                    ))}
                  </div>
                  <label className="block space-y-1">
                    <span className="text-sm">
                      {uiText("Folder for the copies (needs a restart)")}
                    </span>
                    <Input
                      required
                      value={policy.root}
                      disabled={busy}
                      onChange={(event) =>
                        setValue({ ...value, policy: { ...policy, root: event.target.value } })
                      }
                    />
                  </label>
                </div>
              )}
              {value.restart_required && (
                <p role="status" className="text-sm text-warning">
                  {uiText("Restart PrintStash to use the new folder.")}
                </p>
              )}
              {!value.available && (
                <p className="text-sm text-muted-foreground">
                  {uiText(
                    "Local copies are not working. Files are read from where they are stored.",
                  )}
                </p>
              )}
              {health !== "ready" && health !== "disabled" && (
                <p role="status" className="text-sm text-warning">
                  {uiText("Local copies need attention")} ({health.replaceAll("_", " ")}).{" "}
                  {uiText("Your original files are not affected.")}
                </p>
              )}
              {detailView === "activity" && (
                <div role="tabpanel" aria-label={uiText("Activity")} className="space-y-4">
                  <dl className="grid grid-cols-2 gap-3 text-sm tabular-nums sm:grid-cols-3">
                    {[
                      [uiText("Use at most"), readableCacheSize(policy.max_bytes)],
                      [uiText("Served from local copies"), `${usage.hit_ratio_percent ?? 0}%`],
                      [uiText("Download saved"), readableCacheSize(usage.bytes_saved ?? 0)],
                      [uiText("Served from a copy"), usage.hits ?? 0],
                      [uiText("Had to be downloaded"), usage.misses ?? 0],
                      [uiText("Completed downloads"), usage.completed_fills ?? 0],
                      [uiText("Copies not saved"), usage.publication_failures ?? 0],
                      [uiText("Damaged copies"), usage.corruptions ?? 0],
                      [uiText("Errors"), usage.errors ?? 0],
                      [uiText("Deleted to make room"), usage.evictions ?? 0],
                      [uiText("Read without a copy"), usage.bypasses ?? 0],
                    ].map(([label, count]) => (
                      <div key={label}>
                        <dt className="text-muted-foreground">{label}</dt>
                        <dd>{count}</dd>
                      </div>
                    ))}
                  </dl>
                  <p className="text-xs text-muted-foreground">
                    {uiText("Last checked:")}{" "}
                    {usage.last_verification
                      ? new Date(usage.last_verification * 1000).toLocaleString(locale)
                      : uiText("No copy checked yet")}
                    .
                  </p>
                  <p className="text-xs text-muted-foreground">
                    {uiText("File type:")} {labels.representation} · {uiText("Storage provider:")}{" "}
                    {labels.backend}
                  </p>
                </div>
              )}
              {pending && (
                <p role="status" className="text-sm text-muted-foreground">
                  {uiText("Freeing space.")} {readableCacheSize(usage.pending_eviction_bytes ?? 0)}{" "}
                  {uiText("wait until nothing is using them.")}
                </p>
              )}
              <div className="settings-card-foot">
                <Button
                  size="sm"
                  type="button"
                  variant="danger"
                  className="mr-auto"
                  disabled={busy}
                  onClick={() => void perform("clear")}
                >
                  {uiText("Delete local copies")}
                </Button>
                <Button
                  size="sm"
                  type="button"
                  variant="outline"
                  disabled={busy}
                  onClick={() => void perform("reset")}
                >
                  {uiText("Use server defaults")}
                </Button>
                <Button size="sm" type="submit" disabled={busy}>
                  {uiText("Save")}
                </Button>
              </div>
              <p className="text-xs text-muted-foreground">
                {uiText(
                  "Copies in use are deleted when nothing needs them. Your original files stay.",
                )}
              </p>
            </form>
          )}
        </div>
      </SettingsCard>
    </Localized>
  );
}
