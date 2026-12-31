import type { ComparisonInsight, DurationInsight } from "@/lib/api/insights";
import { isComparison, isDuration, segmentPhrase, type AnyInsight } from "@/lib/insight-groups";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";

export type MeasuredInsight = ComparisonInsight | DurationInsight;

export const COMPARISONS = [
  "printers",
  "models",
  "self",
  "service",
  "temperature",
  "ending",
] as const;
export type Comparison = (typeof COMPARISONS)[number];

export interface ComparisonHeading {
  title: string;
  cohort: string;
  reference: string;
}

export function comparisonHeading(comparison: Comparison): ComparisonHeading {
  switch (comparison) {
    case "printers":
      return {
        title: uiText("insights.vsPrinters"),
        cohort: uiText("This printer"),
        reference: uiText("insights.otherPrinters"),
      };
    case "models":
      return {
        title: uiText("insights.vsModels"),
        cohort: uiText("insights.thisModel"),
        reference: uiText("insights.otherModels"),
      };
    case "self":
      return {
        title: uiText("insights.vsSelf"),
        cohort: uiText("Last 30 days"),
        reference: uiText("insights.daysBefore"),
      };
    case "service":
      return {
        title: uiText("insights.sinceService"),
        cohort: uiText("insights.after300Hours"),
        reference: uiText("insights.before300Hours"),
      };
    case "temperature":
      return {
        title: uiText("insights.byTemperature"),
        cohort: uiText("insights.inRange"),
        reference: uiText("insights.outOfRange"),
      };
    case "ending":
      return {
        title: uiText("insights.beforeEnd"),
        cohort: uiText("Failed prints"),
        reference: uiText("Completed prints"),
      };
  }
}

export function comparisonOf(finding: MeasuredInsight): Comparison {
  if (isDuration(finding)) return "printers";
  switch (finding.kind) {
    case "printer_failure":
    case "segment_failure":
    case "filament_drift":
      return "printers";
    case "model_failure":
      return finding.label === "model" ? "models" : "printers";
    case "printer_degradation":
    case "filament_waste":
    case "cost_drift":
      return "self";
    case "maintenance_drift":
      return "service";
    case "temperature_failure":
      return "temperature";
    case "thermal_instability":
      return "ending";
  }
}

function splitLabel(label: string): readonly [string, string] {
  const at = label.lastIndexOf(" · ");
  return at === -1 ? ["", label] : [label.slice(0, at), label.slice(at + 3)];
}

function temperatureLabel(label: string) {
  const [material, range] = splitLabel(label);
  switch (range) {
    case "chamber <30 °C":
      return uiText("insights.coldChamber", { material });
    case "bed deviation ≥5 °C":
      return uiText("insights.bedOff", { material });
    case "nozzle deviation ≥5 °C":
      return uiText("insights.nozzleOff", { material });
    default:
      return label;
  }
}

export function insightLabel(finding: MeasuredInsight): string {
  if (isDuration(finding))
    return uiText(
      finding.direction === "slower" ? "insights.takesLonger" : "insights.finishesSooner",
      { profile: finding.filament_profile_name },
    );
  switch (finding.kind) {
    case "printer_failure":
      return uiText("insights.allPrints");
    case "segment_failure":
      return segmentPhrase(finding.label);
    case "model_failure":
      return finding.label === "model"
        ? uiText("insights.allPrints")
        : uiText("insights.modelRow", { model: finding.model_name ?? uiText("Unknown") });
    case "printer_degradation":
      return uiText("Failed prints");
    case "filament_waste":
      return finding.label
        ? uiText("insights.materialWaste", { material: finding.label })
        : uiText("insights.waste");
    case "cost_drift":
      return uiText(
        splitLabel(finding.label)[1] === "lower" ? "insights.costLess" : "insights.costMore",
      );
    case "filament_drift": {
      const [material, direction] = splitLabel(finding.label);
      return uiText(direction === "below" ? "insights.usesLess" : "insights.usesMore", {
        material,
      });
    }
    case "maintenance_drift":
      return finding.label;
    case "temperature_failure":
      return temperatureLabel(finding.label);
    case "thermal_instability":
      return uiText("insights.unsteadyNozzle");
  }
}

export interface DayWords {
  flagged: string;
  rest: string;
}

export function dayWords(finding: MeasuredInsight): DayWords {
  if (isDuration(finding))
    return { flagged: uiText("insights.offEstimate"), rest: uiText("insights.onEstimate") };
  switch (finding.metric) {
    case "success_rate":
      return { flagged: uiText("Failed"), rest: uiText("Completed") };
    case "failed_waste":
      return { flagged: uiText("insights.wasted"), rest: uiText("insights.otherPrints") };
    case "thermal_deviation":
      return { flagged: uiText("insights.unsteady"), rest: uiText("insights.steady") };
    case "filament_accuracy":
    case "print_cost":
      return { flagged: uiText("insights.offEstimate"), rest: uiText("insights.onEstimate") };
  }
}

export function coversAll(finding: MeasuredInsight) {
  return !isDuration(finding) && finding.kind === "printer_failure";
}

export function countsFailures(finding: MeasuredInsight) {
  return !isDuration(finding) && finding.metric === "success_rate";
}

export function measuredInsights(findings: readonly AnyInsight[]): MeasuredInsight[] {
  return findings.filter(
    (finding): finding is MeasuredInsight => isDuration(finding) || isComparison(finding),
  );
}

export function timesAsOften({ cohort, reference }: MeasuredInsight): string | null {
  return reference.value > 0
    ? formatNumber(cohort.value / reference.value, { maximumFractionDigits: 1 })
    : null;
}
