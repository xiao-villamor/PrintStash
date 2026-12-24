import { ChartBar } from "@/components/statistics/chart-bar";
import { useEffect, useId, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { InsightActionsMenu, type InsightMenuAction } from "@/components/insight-controls";
import { InsightEvidenceSeries } from "@/components/insight-evidence-series";
import { InsightNotificationSettings } from "@/components/insight-notification-settings";
import { StatsPanel } from "@/components/statistics/stats-panel";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { ErrorState } from "@/components/ui/error-state";
import { Input } from "@/components/ui/input";
import {
  confirmDurationCorrection,
  confirmMaintenanceWindow,
  getCatalogInsights,
  getDurationInsights,
  type ComparisonInsight,
  type DurationInsight,
  type OperationalInsight,
} from "@/lib/api/insights";
import { useAuth } from "@/lib/auth-context";
import { userMessage } from "@/lib/errors";
import { followAnalyticsInsights } from "@/lib/events";
import { formatNumber } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import {
  groupInsights,
  isComparison,
  isDuration,
  segmentLabel,
  type AnyInsight,
  type InsightGroup,
} from "@/lib/insight-groups";
import { Link } from "@/lib/link";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import { uiText, type MessageKey } from "@/lib/locale";
import { insightKeys, insightTitles } from "@/lib/queries/insights";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";

const comparisonLabels = {
  segment_failure: ["This printer", "Comparable printers"],
  temperature_failure: ["Prints in this temperature range", "Other measured prints"],
  thermal_instability: ["Failed prints", "Completed prints"],
  filament_drift: ["This printer", "Comparable printers"],
  maintenance_drift: ["After 300 printing hours", "Before 300 printing hours"],
  printer_degradation: ["Last 30 days", "Previous 30 days"],
  printer_failure: ["This printer", "Rest of the fleet"],
  model_failure: ["Selected model or printer", "Comparable prints"],
  filament_waste: ["Last 30 days", "Previous 30 days"],
  cost_drift: ["Last 30 days", "Previous 30 days"],
} satisfies Record<ComparisonInsight["kind"], readonly [MessageKey, MessageKey]>;

function percent(value: number) {
  return formatNumber(value, { style: "percent", maximumFractionDigits: 1 });
}

function localInput(date: Date) {
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

function MaintenanceConfirmation({
  finding,
  onClose,
}: {
  finding: ComparisonInsight;
  onClose: () => void;
}) {
  const [authority] = useState(getSessionVersion);
  const [opened] = useState(Date.now);
  const [observedThrough] = useState(finding.observed_through);
  const [startsAt, setStartsAt] = useState(() => localInput(new Date(Date.now() + 60 * 60_000)));
  const [endsAt, setEndsAt] = useState(() => localInput(new Date(Date.now() + 2 * 60 * 60_000)));
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async () => {
      requireSessionVersion(authority);
      await confirmMaintenanceWindow(finding.id, {
        observed_through: observedThrough,
        starts_at: new Date(startsAt).toISOString(),
        ends_at: new Date(endsAt).toISOString(),
        confirmed: true,
      });
      requireSessionVersion(authority);
    },
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: insightKeys });
      onClose();
    },
  });
  return (
    <ConfirmModal
      open
      onClose={onClose}
      onConfirm={() => mutation.mutate()}
      busy={mutation.isPending}
      confirmDisabled={
        !(Date.parse(endsAt) > Date.parse(startsAt) && Date.parse(startsAt) > opened)
      }
      variant="default"
      title={uiText("Schedule maintenance")}
      description={uiText(
        "The printer will be unavailable for new queued jobs during this window.",
      )}
      confirmLabel={uiText("Schedule window")}
    >
      <div className="space-y-3">
        <label className="block text-sm">
          {uiText("Start date")}
          <Input
            type="datetime-local"
            value={startsAt}
            onChange={(event) => setStartsAt(event.target.value)}
          />
        </label>
        <label className="block text-sm">
          {uiText("End date")}
          <Input
            type="datetime-local"
            value={endsAt}
            onChange={(event) => setEndsAt(event.target.value)}
          />
        </label>
        {mutation.isError && (
          <p role="alert" className="text-sm text-destructive">
            {userMessage(mutation.error)}
          </p>
        )}
      </div>
    </ConfirmModal>
  );
}

function DurationCorrection({
  finding,
  factor,
  onClose,
}: {
  finding: DurationInsight;
  factor: string;
  onClose: () => void;
}) {
  const [authority] = useState(getSessionVersion);
  const [observedThrough] = useState(finding.observed_through);
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async () => {
      requireSessionVersion(authority);
      await confirmDurationCorrection(finding.id, observedThrough);
      requireSessionVersion(authority);
    },
    onSuccess: async () => {
      onClose();
      await Promise.all([
        client.invalidateQueries({ queryKey: insightKeys }),
        client.invalidateQueries({ queryKey: ["queue-advice"] }),
      ]);
    },
  });
  return (
    <ConfirmModal
      open
      onClose={onClose}
      onConfirm={() => mutation.mutate()}
      busy={mutation.isPending}
      variant="default"
      title={uiText("Apply estimate correction")}
      description={uiText("Multiply matching queue estimates by {value1} on this printer.", {
        value1: factor,
      })}
      confirmLabel={uiText("Apply correction")}
    >
      {mutation.isError && (
        <p role="alert" className="text-sm text-destructive">
          {userMessage(mutation.error)}
        </p>
      )}
    </ConfirmModal>
  );
}

/** The two sides a comparison sets against each other, for this finding. */
function sides(finding: ComparisonInsight): readonly [string, string] {
  if (finding.kind === "model_failure")
    return finding.label === "model"
      ? [uiText("insights.thisModel"), uiText("insights.otherModels")]
      : [uiText("insights.onThisPrinter"), uiText("insights.onOtherPrinters")];
  const [cohort, reference] = comparisonLabels[finding.kind];
  return [uiText(cohort), uiText(reference)];
}

// Kinds whose flagged prints are failures; the rest count drift, waste or instability.
const FAILURE_KINDS = new Set<ComparisonInsight["kind"]>([
  "segment_failure",
  "temperature_failure",
  "maintenance_drift",
  "printer_degradation",
  "printer_failure",
  "model_failure",
]);

/** One side of a comparison in words: its share, and the prints behind it. */
function sideText(label: string, rate: ComparisonInsight["cohort"], failures: boolean) {
  return uiText(failures ? "insights.sideFailed" : "insights.sideShare", {
    side: label,
    rate: percent(rate.value),
    count: formatNumber(rate.numerator),
    total: formatNumber(rate.denominator),
  });
}

function interval(rate: ComparisonInsight["cohort"]) {
  return uiText("insights.interval", { low: percent(rate.ci95[0]), high: percent(rate.ci95[1]) });
}

/** The cohort's rate as a bar, with the reference as a tick on the same scale. */
function GapBar({ cohort, reference }: { cohort: number; reference: number }) {
  const scale = Math.max(cohort, reference, 0.01) * 1.1;
  return (
    <div aria-hidden className="relative h-1.5 w-full rounded-full bg-muted">
      <ChartBar
        className="h-1.5 rounded-full bg-destructive"
        style={{ width: `${(cohort / scale) * 100}%` }}
      />
      <div
        className="absolute -top-1 h-3.5 w-0.5 bg-foreground/70"
        style={{ left: `${(reference / scale) * 100}%` }}
      />
    </div>
  );
}

function ratio(cohort: number, reference: number) {
  return reference > 0
    ? `${formatNumber(cohort / reference, { maximumFractionDigits: 1 })}×`
    : null;
}

interface RowText {
  title: string;
  detail: string | null;
}

function rowText(finding: AnyInsight): RowText {
  if (isDuration(finding))
    return {
      title: uiText(
        finding.direction === "slower"
          ? "Prints take longer than estimated"
          : "Prints finish sooner than estimated",
      ),
      detail: `${finding.filament_profile_name} · ${finding.slicer_name}`,
    };
  if (!isComparison(finding))
    return { title: uiText(insightTitles[finding.evidence.kind]), detail: null };
  if (finding.kind === "segment_failure") {
    const segment = segmentLabel(finding.label);
    return { title: `${segment.dimension} · ${segment.value}`, detail: null };
  }
  if (finding.kind === "model_failure")
    return {
      title: uiText("insights.modelRow", { model: finding.model_name ?? uiText("Unknown") }),
      detail: null,
    };
  return {
    title: uiText(insightTitles[finding.kind]),
    detail: finding.label && finding.label !== "printer" ? finding.label : null,
  };
}

function operationalText(finding: OperationalInsight) {
  const { evidence } = finding;
  return evidence.kind === "fleet_imbalance"
    ? uiText("Idle for {value1} seconds with {value2} jobs waiting.", {
        value1: evidence.observed_idle_seconds,
        value2: evidence.queued,
      })
    : uiText("Spool #{value1} has {value2} g left. Its queued prints need {value3} g.", {
        value1: evidence.spool_id,
        value2: formatNumber(evidence.remaining_grams, { maximumFractionDigits: 1 }),
        value3: formatNumber(evidence.required_grams, { maximumFractionDigits: 1 }),
      });
}

function findingLink(finding: AnyInsight) {
  if (isDuration(finding)) return null;
  if (finding.action === "open_model" && finding.model_id !== null)
    return { href: `/models/${finding.model_id}?tab=history`, label: uiText("View model") };
  if (finding.action === "open_routing")
    return { href: "/printers?tab=queue", label: uiText("Review the queue") };
  if (finding.action === "open_spool")
    return { href: "/settings?section=spoolman", label: uiText("View spool inventory") };
  return null;
}

function FindingRow({ finding }: { finding: AnyInsight }) {
  const [dialog, setDialog] = useState<"maintenance" | "correction" | null>(null);
  const text = rowText(finding);
  const link = findingLink(finding);
  const actions: InsightMenuAction[] = [];
  const factor = isDuration(finding)
    ? formatNumber(finding.duration_factor, { maximumFractionDigits: 2 })
    : "";
  if (isDuration(finding)) {
    const applied = finding.applied_factor === finding.duration_factor;
    actions.push({
      label: uiText(applied ? "Correction applied" : "Apply estimate correction"),
      onSelect: () => setDialog("correction"),
      disabled: applied || finding.duration_factor <= 0,
    });
  }
  if (isComparison(finding) && finding.action === "create_maintenance")
    actions.push({
      label: uiText(
        finding.maintenance_window_id === null ? "Schedule maintenance" : "Maintenance scheduled",
      ),
      onSelect: () => setDialog("maintenance"),
      disabled: finding.maintenance_window_id !== null,
    });
  const rates = isDuration(finding) || isComparison(finding) ? finding : null;
  const comparison = isComparison(finding) ? finding : null;
  const [cohortSide, referenceSide] = comparison ? sides(comparison) : ["", ""];
  const failures = comparison !== null && FAILURE_KINDS.has(comparison.kind);
  const times = rates ? ratio(rates.cohort.value, rates.reference.value) : null;
  const evidence = isDuration(finding)
    ? ({
        metric: "duration_accuracy",
        label: uiText("Share of matching prints by day (UTC)"),
      } as const)
    : isComparison(finding)
      ? ({
          metric: finding.metric,
          label: uiText("Share of matching prints by day (UTC)"),
        } as const)
      : finding.evidence.kind === "fleet_imbalance"
        ? ({
            metric: "printer_utilization",
            label: uiText("Observed idle time (seconds)"),
          } as const)
        : ({ metric: "spool_consumption", label: uiText("Required filament (g)") } as const);
  return (
    <tr className="border-t align-middle hover:bg-muted/50">
      <th scope="row" className="py-2.5 pl-4 pr-2 text-left font-normal">
        <div className="font-medium">{text.title}</div>
        {comparison && (
          <p className="text-sm text-muted-foreground">
            <span title={interval(comparison.cohort)}>
              {sideText(cohortSide, comparison.cohort, failures)}
              <span className="sr-only">, {interval(comparison.cohort)}</span>
            </span>
            {" · "}
            <span title={interval(comparison.reference)}>
              {sideText(referenceSide, comparison.reference, failures)}
              <span className="sr-only">, {interval(comparison.reference)}</span>
            </span>
          </p>
        )}
        {(text.detail || link || isDuration(finding)) && (
          <div className="flex flex-wrap gap-x-2 text-xs text-muted-foreground">
            {isDuration(finding) && (
              <span>
                {uiText("Median duration: {value1}× the slicer estimate", { value1: factor })}
              </span>
            )}
            {text.detail && <span>{text.detail}</span>}
            {link && (
              <Link href={link.href} className="underline hover:text-foreground">
                {link.label}
              </Link>
            )}
          </div>
        )}
      </th>
      <td className="px-2">
        {rates ? (
          <div className="flex items-center gap-2">
            <GapBar cohort={rates.cohort.value} reference={rates.reference.value} />
            <span className="w-24 shrink-0 text-right font-mono text-xs font-semibold tabular-nums text-destructive">
              {times ? uiText("insights.timesShort", { times }) : uiText("insights.noneElsewhere")}
            </span>
          </div>
        ) : (
          !isDuration(finding) &&
          !isComparison(finding) && <span className="text-sm">{operationalText(finding)}</span>
        )}
      </td>
      <td className="px-2">
        <InsightEvidenceSeries
          id={finding.id}
          observedThrough={finding.observed_through}
          metric={evidence.metric}
          label={evidence.label}
        />
      </td>
      <td className="w-12 py-1 pl-1 pr-3">
        <InsightActionsMenu finding={finding} subject={text.title} actions={actions} />
        {dialog === "maintenance" && isComparison(finding) && (
          <MaintenanceConfirmation finding={finding} onClose={() => setDialog(null)} />
        )}
        {dialog === "correction" && isDuration(finding) && (
          <DurationCorrection finding={finding} factor={factor} onClose={() => setDialog(null)} />
        )}
      </td>
    </tr>
  );
}

// Reference phrases are written for the comparison sentence. Row labels are standalone.
const headlineReferences = {
  segment_failure: "insights.referenceComparablePrinters",
  temperature_failure: "insights.referenceOtherMeasuredPrints",
  thermal_instability: "insights.referenceCompletedPrints",
  filament_drift: "insights.referenceComparablePrinters",
  maintenance_drift: "insights.referenceBefore300Hours",
  printer_degradation: "insights.referencePrevious30Days",
  printer_failure: "insights.referenceRestOfFleet",
  filament_waste: "insights.referencePrevious30Days",
  cost_drift: "insights.referencePrevious30Days",
} satisfies Record<Exclude<ComparisonInsight["kind"], "model_failure">, MessageKey>;

function GroupHeadline({ group }: { group: InsightGroup }) {
  const { headline } = group;
  if (!headline) return null;
  // A setting's comparison speaks only for prints with that setting; say which.
  const segment = headline.kind === "segment_failure" ? segmentLabel(headline.label) : null;
  const referenceKey =
    headline.kind === "model_failure"
      ? headline.label === "model"
        ? "insights.referenceOtherModels"
        : "insights.referenceOnOtherPrinters"
      : headlineReferences[headline.kind];
  const comparison = uiText(referenceKey);
  const reference = segment
    ? uiText("insights.referenceWithSetting", { comparison, ...segment })
    : comparison;
  const times = ratio(headline.cohort.value, headline.reference.value);
  return (
    <div className="flex flex-col gap-1 border-b px-4 py-3">
      <p className="text-sm">
        <span className="font-semibold text-destructive">
          {times
            ? uiText("insights.headlineTimes", { times, reference })
            : uiText("insights.headlineHigher", { reference })}
        </span>
        {uiText(segment ? "insights.headlineSegmentRates" : "insights.headlineRates", {
          rate: percent(headline.cohort.value),
          referenceRate: percent(headline.reference.value),
        })}
      </p>
      {group.settings >= 3 && (
        <p className="text-sm text-muted-foreground">
          {uiText("insights.printerWide", { count: group.settings })}
        </p>
      )}
    </div>
  );
}

function groupTitle(group: InsightGroup) {
  const { subject } = group;
  if (subject.kind === "fleet") return uiText("insights.fleet");
  return (
    <Link
      href={subject.kind === "printer" ? `/printers/${subject.id}` : `/models/${subject.id}`}
      className="hover:underline"
    >
      {subject.name}
    </Link>
  );
}

function groupLink(group: InsightGroup) {
  const { subject } = group;
  if (subject.kind === "printer")
    return { href: `/printers/${subject.id}?tab=jobs`, label: uiText("View print history") };
  if (subject.kind === "model")
    return { href: `/models/${subject.id}?tab=history`, label: uiText("View model") };
  return null;
}

function InsightGroupPanel({ group }: { group: InsightGroup }) {
  const link = groupLink(group);
  return (
    <StatsPanel
      title={groupTitle(group)}
      status={
        <span className="flex items-center gap-3">
          {uiText("insights.findingCount", { count: group.findings.length })}
          {link && (
            <Link href={link.href} className="text-foreground underline">
              {link.label}
            </Link>
          )}
        </span>
      }
    >
      <GroupHeadline group={group} />
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-xs text-muted-foreground">
              <th scope="col" className="py-2 pl-4 pr-2 font-medium">
                {uiText("insights.finding")}
              </th>
              <th scope="col" className="w-64 px-2 font-medium">
                {uiText("insights.comparedWith")}
              </th>
              <th scope="col" className="w-36 px-2 font-medium">
                {uiText("insights.byDay")}
              </th>
              <th scope="col" className="w-12 pl-1 pr-3">
                <span className="sr-only">{uiText("Actions")}</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {group.findings.map((finding) => (
              <FindingRow key={`${finding.id}:${finding.opened_at}`} finding={finding} />
            ))}
          </tbody>
        </table>
      </div>
    </StatsPanel>
  );
}

/** How strongly a group stands out: its headline's ratio; the fleet always last. */
function severity(group: InsightGroup) {
  if (group.subject.kind === "fleet") return -1;
  const { headline } = group;
  if (!headline || headline.reference.value <= 0) return group.findings.length / 100;
  return headline.cohort.value / headline.reference.value;
}

function groupName(group: InsightGroup) {
  return group.subject.kind === "fleet" ? uiText("insights.fleet") : group.subject.name;
}

/**
 * Every printer, Model and the fleet with findings, most striking first, beside
 * the selected one's findings. A long list can be searched by name.
 */
function InsightBrowser({ groups }: { groups: InsightGroup[] }) {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const [search, setSearch] = useState("");
  const ordered = [...groups].sort((left, right) => severity(right) - severity(left));
  const query = search.trim().toLocaleLowerCase();
  const shown = query
    ? ordered.filter((group) => groupName(group).toLocaleLowerCase().includes(query))
    : ordered;
  const selected =
    ordered.find((group) => group.key === params.get("insight")) ?? ordered[0] ?? null;
  function select(key: string) {
    const target = new URLSearchParams(params);
    target.set("insight", key);
    router.replace(`${pathname}?${target}`, { resetScroll: false });
  }
  return (
    <div className="grid items-start gap-4 lg:grid-cols-[20rem_minmax(0,1fr)]">
      <StatsPanel
        title={uiText("insights.needsAttention")}
        status={uiText("insights.subjectCount", { count: groups.length })}
      >
        {groups.length > 6 && (
          <div className="border-b p-2">
            <Input
              type="search"
              aria-label={uiText("insights.searchSubjects")}
              placeholder={uiText("insights.searchSubjects")}
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              className="h-8"
            />
          </div>
        )}
        <ul aria-label={uiText("insights.needsAttention")} className="flex flex-col p-1">
          {shown.map((group) => {
            const times = group.headline
              ? ratio(group.headline.cohort.value, group.headline.reference.value)
              : null;
            return (
              <li key={group.key}>
                <button
                  type="button"
                  aria-current={selected?.key === group.key ? "true" : undefined}
                  onClick={() => select(group.key)}
                  className={`flex w-full items-center gap-3 rounded-md px-3 py-2 text-left hover:bg-muted ${
                    selected?.key === group.key ? "bg-accent" : ""
                  }`}
                >
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium">{groupName(group)}</span>
                    <span className="block text-xs text-muted-foreground">
                      {uiText("insights.findingCount", { count: group.findings.length })}
                    </span>
                  </span>
                  {times && (
                    <span className="font-mono text-xs font-semibold tabular-nums text-destructive">
                      {uiText("insights.timesShort", { times })}
                    </span>
                  )}
                </button>
              </li>
            );
          })}
          {!shown.length && (
            <li className="px-3 py-2 text-sm text-muted-foreground">
              {uiText("insights.noMatch")}
            </li>
          )}
        </ul>
      </StatsPanel>
      {selected && <InsightGroupPanel key={selected.key} group={selected} />}
    </div>
  );
}

export function PrintInsights({
  printerId,
  profileId,
  modelId,
  standalone = false,
}: {
  printerId?: number;
  profileId?: number;
  modelId?: number;
  standalone?: boolean;
}) {
  useUiLocale();
  const heading = useId();
  const { user } = useAuth();
  const durationEnabled = user?.is_superuser === true && modelId === undefined;
  const catalogEnabled = Boolean(user) && profileId === undefined;
  const duration = useQuery({
    queryKey: [...insightKeys, "duration", user?.id, printerId, profileId],
    queryFn: ({ signal }) => getDurationInsights({ printerId, profileId }, signal),
    enabled: durationEnabled,
    staleTime: 30_000,
    retry: false,
  });
  const catalog = useQuery({
    queryKey: [...insightKeys, "catalog", user?.id, printerId, modelId],
    queryFn: ({ signal }) => getCatalogInsights({ printerId, modelId }, signal),
    enabled: catalogEnabled,
    staleTime: 30_000,
    retry: false,
  });
  const client = useQueryClient();
  useEffect(() => {
    if (!durationEnabled && !catalogEnabled) return;
    return followAnalyticsInsights(() => void client.invalidateQueries({ queryKey: insightKeys }));
  }, [client, durationEnabled, catalogEnabled]);
  const findings: AnyInsight[] = [...(duration.data ?? []), ...(catalog.data ?? [])];
  const groups = groupInsights(findings);
  const pending = (durationEnabled && duration.isPending) || (catalogEnabled && catalog.isPending);
  const failed = duration.isError || catalog.isError;
  if (!user || (!standalone && !findings.length)) return null;
  return (
    <section aria-labelledby={heading} className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2
          id={heading}
          className={standalone ? "text-sm text-muted-foreground" : "text-base font-semibold"}
        >
          {standalone && findings.length
            ? uiText("insights.findingCount", { count: findings.length })
            : uiText("Print insights")}
        </h2>
        {standalone && user.is_superuser && <InsightNotificationSettings userId={user.id} />}
      </div>
      {pending && (
        <p role="status" className="text-sm text-muted-foreground">
          {uiText("Loading insights…")}
        </p>
      )}
      {failed && (
        <ErrorState
          message={uiText("Could not load insights.")}
          retryLabel={uiText("Retry")}
          onRetry={() => {
            if (durationEnabled) void duration.refetch();
            if (catalogEnabled) void catalog.refetch();
          }}
        />
      )}
      {!pending && !failed && !findings.length && (
        <p className="rounded-lg border bg-card px-4 py-6 text-sm text-muted-foreground">
          {uiText("No active insights.")}
        </p>
      )}
      {standalone && groups.length > 0 ? (
        <InsightBrowser groups={groups} />
      ) : (
        groups.map((group) => <InsightGroupPanel key={group.key} group={group} />)
      )}
    </section>
  );
}
