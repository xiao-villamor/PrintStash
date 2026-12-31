import { lazy, Suspense, useEffect, useId, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { MaintenanceConfirmation } from "@/components/insight-dialogs";
import { InsightNotificationSettings } from "@/components/insight-notification-settings";
import { InsightTable } from "@/components/insight-table";
import { StatsPanel } from "@/components/statistics/stats-panel";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import {
  getCatalogInsights,
  getDurationInsights,
  type ComparisonInsight,
} from "@/lib/api/insights";
import { useAuth } from "@/lib/auth-context";
import { followAnalyticsInsights } from "@/lib/events";
import { formatNumber } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { measuredInsights, timesAsOften } from "@/lib/insight-comparison";
import {
  groupInsights,
  isComparison,
  segmentLabel,
  type AnyInsight,
  type InsightGroup,
} from "@/lib/insight-groups";
import { Link } from "@/lib/link";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import { uiText, type MessageKey } from "@/lib/locale";
import { insightKeys } from "@/lib/queries/insights";

const InsightDayChart = lazy(() =>
  import("@/components/insight-day-chart").then((module) => ({ default: module.InsightDayChart })),
);

function percent(value: number) {
  return formatNumber(value, { style: "percent", maximumFractionDigits: 1 });
}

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

function verdictText(headline: ComparisonInsight) {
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
  const times = timesAsOften(headline);
  return times === null
    ? uiText("insights.headlineHigher", { reference })
    : uiText("insights.headlineTimes", { times, reference });
}

function GroupVerdict({ group }: { group: InsightGroup }) {
  const [scheduling, setScheduling] = useState(false);
  const { headline, subject } = group;
  if (!headline) return null;
  const due = group.findings.find(
    (finding): finding is ComparisonInsight =>
      isComparison(finding) &&
      finding.action === "create_maintenance" &&
      finding.maintenance_window_id === null,
  );
  return (
    <div className="flex flex-wrap items-center gap-x-6 gap-y-3 border-b px-4 py-4">
      <div className="min-w-0 flex-1 basis-80 space-y-1">
        <p className="flex items-center gap-2.5 text-lg font-semibold">
          <span aria-hidden className="size-2 shrink-0 rounded-full bg-destructive" />
          {verdictText(headline)}
        </p>
        <p className="text-sm text-muted-foreground">
          {group.settings >= 3
            ? uiText("insights.printerWide", { count: group.settings })
            : uiText(
                headline.kind === "segment_failure"
                  ? "insights.headlineSegmentRates"
                  : "insights.headlineRates",
                {
                  rate: percent(headline.cohort.value),
                  referenceRate: percent(headline.reference.value),
                },
              )}
        </p>
      </div>
      <div className="flex flex-wrap gap-2">
        {due && (
          <Button variant="outline" size="sm" onClick={() => setScheduling(true)}>
            {uiText("Schedule maintenance")}
          </Button>
        )}
        {subject.kind === "printer" && (
          <Button asChild size="sm">
            <Link href={`/statistics?tab=printer-history&printer=${subject.id}&state=failed`}>
              {uiText("insights.failedPrints")}
            </Link>
          </Button>
        )}
      </div>
      {scheduling && due && (
        <MaintenanceConfirmation finding={due} onClose={() => setScheduling(false)} />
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
  const measured = measuredInsights(group.findings);
  const [pickedId, setPickedId] = useState<number | null>(null);
  const picked =
    measured.find((finding) => finding.id === pickedId) ??
    measured.find((finding) => finding.id === group.headline?.id) ??
    measured[0];
  return (
    <div className="min-w-0 space-y-4">
      <StatsPanel
        title={groupTitle(group)}
        status={
          link && (
            <Link href={link.href} className="text-foreground underline">
              {link.label}
            </Link>
          )
        }
      >
        <GroupVerdict group={group} />
        <InsightTable
          findings={group.findings}
          pickedId={picked?.id ?? null}
          onPick={setPickedId}
        />
      </StatsPanel>
      {picked && (
        <Suspense fallback={<Skeleton className="h-64 w-full" />}>
          <InsightDayChart finding={picked} subject={groupName(group)} />
        </Suspense>
      )}
    </div>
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
            const times = group.headline ? timesAsOften(group.headline) : null;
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
                    <span className="text-xs font-semibold tabular-nums text-destructive">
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
  const printers = groups.filter(({ subject }) => subject.kind === "printer").length;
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
            ? [
                printers > 0 && uiText("insights.printersToCheck", { count: printers }),
                uiText("insights.findingCount", { count: findings.length }),
              ]
                .filter(Boolean)
                .join(" · ")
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
