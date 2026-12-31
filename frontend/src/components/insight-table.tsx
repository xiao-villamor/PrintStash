import { useState } from "react";

import { InsightActionsMenu, type InsightMenuAction } from "@/components/insight-controls";
import { DurationCorrection, MaintenanceConfirmation } from "@/components/insight-dialogs";
import { ChartBar } from "@/components/statistics/chart-bar";
import type { OperationalInsight } from "@/lib/api/insights";
import { formatNumber } from "@/lib/format";
import {
  comparisonHeading,
  comparisonOf,
  COMPARISONS,
  coversAll,
  countsFailures,
  insightLabel,
  measuredInsights,
  timesAsOften,
  type MeasuredInsight,
} from "@/lib/insight-comparison";
import { isComparison, isDuration, type AnyInsight } from "@/lib/insight-groups";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { insightTitles } from "@/lib/queries/insights";
import { cn } from "@/lib/utils";

function GapBar({
  cohort,
  reference,
  scale,
}: {
  cohort: number;
  reference: number;
  scale: number;
}) {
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

function RateCell({ rate, failures }: { rate: MeasuredInsight["cohort"]; failures: boolean }) {
  return (
    <td className="px-2 whitespace-nowrap tabular-nums">
      <span className="font-semibold">
        {formatNumber(rate.value, { style: "percent", maximumFractionDigits: 1 })}
      </span>{" "}
      <span className="text-xs text-muted-foreground">
        {uiText(failures ? "insights.countFailed" : "insights.countOf", {
          count: formatNumber(rate.numerator),
          total: formatNumber(rate.denominator),
        })}
      </span>
    </td>
  );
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

function FindingLink({ finding }: { finding: AnyInsight }) {
  const link = findingLink(finding);
  return (
    link && (
      <Link href={link.href} className="relative text-xs underline hover:text-foreground">
        {link.label}
      </Link>
    )
  );
}

function FindingRow({
  finding,
  scale,
  picked,
  onPick,
}: {
  finding: MeasuredInsight;
  scale: number;
  picked: boolean;
  onPick: (id: number) => void;
}) {
  const [dialog, setDialog] = useState<"maintenance" | "correction" | null>(null);
  const label = insightLabel(finding);
  const times = timesAsOften(finding);
  const comparison = comparisonOf(finding);
  const failures = countsFailures(finding) && comparison !== "self";
  const factor = isDuration(finding)
    ? formatNumber(finding.duration_factor, { maximumFractionDigits: 2 })
    : "";
  const actions: InsightMenuAction[] = [];
  if (isDuration(finding)) {
    const applied = finding.applied_factor === finding.duration_factor;
    actions.push({
      label: uiText(applied ? "Correction applied" : "Apply estimate correction"),
      onSelect: () => setDialog("correction"),
      disabled: applied || finding.duration_factor <= 0,
    });
  } else if (finding.action === "create_maintenance") {
    const scheduled = finding.maintenance_window_id !== null;
    actions.push({
      label: uiText(scheduled ? "Maintenance scheduled" : "Schedule maintenance"),
      onSelect: () => setDialog("maintenance"),
      disabled: scheduled,
    });
  }
  return (
    <tr className={cn("relative border-t", picked ? "bg-accent" : "hover:bg-muted/50")}>
      <th scope="row" className="py-2.5 pr-2 pl-4 text-left font-normal">
        <button
          type="button"
          aria-pressed={picked}
          className="rounded-sm text-start font-medium outline-none after:absolute after:inset-0 focus-visible:ring-2 focus-visible:ring-ring"
          onClick={() => onPick(finding.id)}
        >
          {label}
        </button>
        <div className="flex flex-wrap gap-x-2 text-xs text-muted-foreground empty:hidden">
          {isDuration(finding) && (
            <span>
              {uiText("Median duration: {value1}× the slicer estimate", { value1: factor })}
              {` · ${finding.slicer_name}`}
            </span>
          )}
          <FindingLink finding={finding} />
        </div>
      </th>
      <RateCell rate={finding.cohort} failures={failures} />
      <RateCell rate={finding.reference} failures={failures} />
      <td className="px-2">
        <GapBar cohort={finding.cohort.value} reference={finding.reference.value} scale={scale} />
      </td>
      <td className="px-2 text-right text-sm font-semibold whitespace-nowrap tabular-nums text-destructive">
        {times === null
          ? uiText(comparison === "self" ? "insights.noneBefore" : "insights.noneElsewhere")
          : uiText("insights.timesShort", { times })}
      </td>
      <td className="relative py-1 pr-3 pl-1">
        <InsightActionsMenu finding={finding} subject={label} actions={actions} />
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

function operationalText({ evidence }: OperationalInsight) {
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

function OperationalRow({ finding }: { finding: OperationalInsight }) {
  const label = uiText(insightTitles[finding.evidence.kind]);
  return (
    <tr className="border-t">
      <th scope="row" className="py-2.5 pr-2 pl-4 text-left font-medium">
        {label}
      </th>
      <td colSpan={4} className="px-2">
        <span className="mr-3">{operationalText(finding)}</span>
        <FindingLink finding={finding} />
      </td>
      <td className="py-1 pr-3 pl-1">
        <InsightActionsMenu finding={finding} subject={label} />
      </td>
    </tr>
  );
}

const SECTION_CELL = "px-2 py-2 text-left text-xs font-medium text-muted-foreground";

export function InsightTable({
  findings,
  pickedId,
  onPick,
}: {
  findings: AnyInsight[];
  pickedId: number | null;
  onPick: (id: number) => void;
}) {
  const measured = measuredInsights(findings);
  const scale =
    1.1 *
    Math.max(0.01, ...measured.flatMap(({ cohort, reference }) => [cohort.value, reference.value]));
  const operational = findings.filter(
    (finding): finding is OperationalInsight => "evidence" in finding,
  );
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[52rem] table-fixed text-sm">
        <colgroup>
          <col className="w-[28%]" />
          <col className="w-[17%]" />
          <col className="w-[17%]" />
          <col />
          <col className="w-32" />
          <col className="w-16" />
        </colgroup>
        {COMPARISONS.map((comparison) => {
          const rows = measured
            .filter((finding) => comparisonOf(finding) === comparison)
            .sort((left, right) => Number(coversAll(right)) - Number(coversAll(left)));
          if (!rows.length) return null;
          const heading = comparisonHeading(comparison);
          return (
            <tbody key={comparison} className="group">
              <tr className="border-t bg-muted/30 group-first-of-type:border-t-0">
                <th scope="colgroup" className="py-2 pr-2 pl-4 text-left font-semibold">
                  {heading.title}
                </th>
                <th scope="col" className={SECTION_CELL}>
                  {heading.cohort}
                </th>
                <th scope="col" className={SECTION_CELL}>
                  {heading.reference}
                </th>
                <td colSpan={3} />
              </tr>
              {rows.map((finding) => (
                <FindingRow
                  key={`${finding.id}:${finding.opened_at}`}
                  finding={finding}
                  scale={scale}
                  picked={finding.id === pickedId}
                  onPick={onPick}
                />
              ))}
            </tbody>
          );
        })}
        {operational.length > 0 && (
          <tbody className="group">
            <tr className="border-t bg-muted/30 group-first-of-type:border-t-0">
              <th scope="colgroup" colSpan={6} className="py-2 pr-2 pl-4 text-left font-semibold">
                {uiText("insights.rightNow")}
              </th>
            </tr>
            {operational.map((finding) => (
              <OperationalRow key={`${finding.id}:${finding.opened_at}`} finding={finding} />
            ))}
          </tbody>
        )}
      </table>
    </div>
  );
}
