import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { AnalyticsSparkline } from "@/components/analytics-sparkline";
import { dailyAnalyticsValues } from "@/lib/analytics-values";
import { InsightFeedbackControls, RateEvidence } from "@/components/insight-controls";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { Input } from "@/components/ui/input";
import { getBusinessSeries } from "@/lib/api/analytics";
import {
  confirmMaintenanceWindow,
  type ComparisonInsight,
  type OperationalInsight,
} from "@/lib/api/insights";
import { insightKeys, insightTitles } from "@/lib/queries/insights";
import { userMessage } from "@/lib/errors";
import { formatNumber } from "@/lib/format";
import { Link } from "@/lib/link";
import { uiText, type MessageKey } from "@/lib/locale";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";

const seriesMeasures = {
  success_rate: { name: "success_rate", label: "Success rate for the selected printer or model" },
  thermal_deviation: {
    name: "mean_deviation_c",
    label: "Recorded nozzle temperature deviation",
  },
  filament_accuracy: { name: "actual_to_estimated", label: "Actual to estimated filament" },
  print_cost: { name: "total_cost", label: "Recorded completed print cost" },
  failed_waste: { name: "measured_grams", label: "Measured filament wasted by failed prints" },
} satisfies Record<ComparisonInsight["metric"], { name: string; label: MessageKey }>;

function ComparisonSeries({ finding }: { finding: ComparisonInsight }) {
  const measure = seriesMeasures[finding.metric];
  const query = useQuery({
    queryKey: ["insight-series", finding.id, finding.observed_through],
    queryFn: ({ signal }) =>
      getBusinessSeries(
        finding.metric,
        {
          step: "day",
          timezone: "UTC",
          weekStart: 0,
          from: finding.observed_from,
          to: finding.observed_through,
          printer: finding.printer_id === null ? undefined : String(finding.printer_id),
          model: finding.model_id === null ? undefined : String(finding.model_id),
          material:
            finding.kind === "filament_waste" &&
            finding.model_id === null &&
            finding.printer_id === null
              ? finding.label
              : undefined,
        },
        signal,
      ),
    retry: false,
  });
  const rows = query.data && "rows" in query.data ? query.data.rows : [];
  if (!rows.length)
    return (
      <p className="text-xs text-muted-foreground">
        {uiText(query.isPending ? "Loading evidence…" : "No series is available.")}
      </p>
    );
  const daily = new Map<string, { amount: number; weight: number }>();
  for (const row of rows) {
    if (finding.metric === "thermal_deviation" && row.keys.sensor !== "nozzle") continue;
    const value = row.values[measure.name];
    if (!value) continue;
    const total = daily.get(row.keys.bucket) ?? { amount: 0, weight: 0 };
    if ("value" in value) {
      if (value.value === null) continue;
      if (finding.metric === "thermal_deviation") {
        total.amount += value.value * value.n;
        total.weight += value.n;
      } else {
        total.amount += value.value;
        total.weight = 1;
      }
    } else {
      total.amount += value.numerator;
      total.weight += value.denominator;
    }
    daily.set(row.keys.bucket, total);
  }
  const values = dailyAnalyticsValues(
    finding.observed_from,
    finding.observed_through,
    Array.from(daily, ([day, { amount, weight }]) => [day, weight ? amount / weight : null]),
  );
  return <AnalyticsSparkline values={values} label={uiText(measure.label)} />;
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

const comparisonLabels = {
  segment_failure: ["This printer", "Comparable printers"],
  temperature_failure: ["Prints in this temperature range", "Other measured prints"],
  thermal_instability: ["Failed prints", "Completed prints"],
  filament_drift: ["This printer", "Comparable printers"],
  maintenance_drift: ["After 300 printing hours", "Before 300 printing hours"],
  printer_degradation: ["Last 30 days", "Previous 30 days"],
  model_failure: ["Selected model or printer", "Comparable prints"],
  filament_waste: ["Last 30 days", "Previous 30 days"],
  cost_drift: ["Last 30 days", "Previous 30 days"],
} satisfies Record<ComparisonInsight["kind"], readonly [MessageKey, MessageKey]>;

export function CatalogInsightCard({
  finding,
}: {
  finding: ComparisonInsight | OperationalInsight;
}) {
  const [open, setOpen] = useState(false);
  const [scheduling, setScheduling] = useState(false);
  const kind = "kind" in finding ? finding.kind : finding.evidence.kind;
  const context = [
    finding.printer_name,
    finding.model_name,
    "label" in finding && finding.kind !== "model_failure" ? finding.label : null,
  ]
    .filter(Boolean)
    .join(" · ");
  const link =
    finding.action === "open_model" && finding.model_id !== null
      ? { href: `/models/${finding.model_id}?tab=history`, label: uiText("View model") }
      : finding.action === "open_printer" && finding.printer_id !== null
        ? { href: `/printers/${finding.printer_id}?tab=jobs`, label: uiText("View print history") }
        : finding.action === "open_routing"
          ? { href: "/printers?tab=queue", label: uiText("Review the queue") }
          : finding.action === "open_spool"
            ? { href: "/settings?section=spoolman", label: uiText("View spool inventory") }
            : null;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{uiText(insightTitles[kind])}</CardTitle>
        {context && <p className="text-sm text-muted-foreground">{context}</p>}
      </CardHeader>
      <CardContent className="space-y-4">
        {"evidence" in finding ? (
          <p className="text-sm">
            {finding.evidence.kind === "fleet_imbalance"
              ? uiText("Idle for {value1} seconds with {value2} jobs waiting.", {
                  value1: finding.evidence.observed_idle_seconds,
                  value2: finding.evidence.queued,
                })
              : uiText("Spool #{value1} has {value2} g left. Its queued prints need {value3} g.", {
                  value1: finding.evidence.spool_id,
                  value2: formatNumber(finding.evidence.remaining_grams, {
                    maximumFractionDigits: 1,
                  }),
                  value3: formatNumber(finding.evidence.required_grams, {
                    maximumFractionDigits: 1,
                  }),
                })}
          </p>
        ) : (
          <>
            <dl className="grid grid-cols-2 gap-3 text-sm">
              <RateEvidence
                label={uiText(comparisonLabels[finding.kind][0])}
                rate={finding.cohort}
              />
              <RateEvidence
                label={uiText(comparisonLabels[finding.kind][1])}
                rate={finding.reference}
              />
            </dl>
            <details onToggle={(event) => setOpen(event.currentTarget.open)}>
              <summary className="cursor-action text-sm font-medium">
                {uiText("Related time series")}
              </summary>
              {open && <ComparisonSeries finding={finding} />}
            </details>
          </>
        )}
        {link && (
          <Link className="text-sm underline" href={link.href}>
            {link.label}
          </Link>
        )}
        {finding.action === "create_maintenance" && "kind" in finding && (
          <>
            <Button
              size="xs"
              disabled={finding.maintenance_window_id !== null}
              onClick={() => setScheduling(true)}
            >
              {uiText(
                finding.maintenance_window_id === null
                  ? "Schedule maintenance"
                  : "Maintenance scheduled",
              )}
            </Button>
            {scheduling && (
              <MaintenanceConfirmation finding={finding} onClose={() => setScheduling(false)} />
            )}
          </>
        )}
        <InsightFeedbackControls finding={finding} />
      </CardContent>
    </Card>
  );
}
