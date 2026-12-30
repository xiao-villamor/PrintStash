import type { ComparisonInsight, DurationInsight, OperationalInsight } from "@/lib/api/insights";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";

export type AnyInsight = DurationInsight | ComparisonInsight | OperationalInsight;

export type InsightSubject =
  | { kind: "printer"; id: number; name: string }
  | { kind: "model"; id: number; name: string }
  | { kind: "fleet" };

export interface InsightGroup {
  key: string;
  subject: InsightSubject;
  findings: AnyInsight[];
  /** The failure comparison with the widest gap, shown as the group's headline. */
  headline: ComparisonInsight | null;
  /**
   * How many unrelated print settings the subject fails more on. Three or more
   * point at the printer itself rather than at any one setting.
   */
  settings: number;
}

export function isDuration(finding: AnyInsight): finding is DurationInsight {
  return "duration_factor" in finding;
}

export function isComparison(finding: AnyInsight): finding is ComparisonInsight {
  return "kind" in finding && "cohort" in finding;
}

function subjectOf(finding: AnyInsight): InsightSubject {
  if (finding.printer_id !== null && finding.printer_name !== null)
    return { kind: "printer", id: finding.printer_id, name: finding.printer_name };
  if (!isDuration(finding) && finding.model_id !== null && finding.model_name !== null)
    return { kind: "model", id: finding.model_id, name: finding.model_name };
  return { kind: "fleet" };
}

function subjectKey(subject: InsightSubject) {
  return subject.kind === "fleet" ? "fleet" : `${subject.kind}:${subject.id}`;
}

function gap(finding: ComparisonInsight) {
  return finding.cohort.value - finding.reference.value;
}

/** How well a kind of comparison speaks for a printer as a whole. */
function headlineOrder(kind: ComparisonInsight["kind"]) {
  switch (kind) {
    case "printer_failure":
      return 4;
    case "segment_failure":
      return 3;
    case "printer_degradation":
      return 2;
    default:
      return 1;
  }
}

/**
 * Which comparison best describes the whole subject. The printer against the
 * rest of the fleet says it directly; failing to that, its broadest setting
 * comparison (the one covering most of its prints) speaks for it against its
 * peers; a trend against its own past comes next; a single model's failures
 * say least about the printer as a whole.
 */
function describesBetter(candidate: ComparisonInsight, current: ComparisonInsight) {
  const order = (finding: ComparisonInsight) => headlineOrder(finding.kind);
  if (order(candidate) !== order(current)) return order(candidate) > order(current);
  return candidate.kind === "segment_failure"
    ? candidate.cohort.denominator > current.cohort.denominator
    : gap(candidate) > gap(current);
}

/**
 * Findings grouped by what they are about: a printer, else a model, else the
 * fleet. One printer that fails on every setting then reads as one problem
 * with several symptoms instead of a card per setting.
 */
export function groupInsights(findings: AnyInsight[]): InsightGroup[] {
  const groups = new Map<string, InsightGroup>();
  for (const finding of findings) {
    const subject = subjectOf(finding);
    const key = subjectKey(subject);
    const group = groups.get(key) ?? { key, subject, findings: [], headline: null, settings: 0 };
    group.findings.push(finding);
    if (isComparison(finding)) {
      if (finding.kind === "segment_failure") group.settings += 1;
      if (
        finding.metric === "success_rate" &&
        (group.headline === null || describesBetter(finding, group.headline))
      )
        group.headline = finding;
    }
    groups.set(key, group);
  }
  for (const group of groups.values())
    group.findings.sort(
      (left, right) =>
        (isComparison(right) ? gap(right) : 0) - (isComparison(left) ? gap(left) : 0),
    );
  return [...groups.values()].sort(
    (left, right) =>
      Number(left.subject.kind === "fleet") - Number(right.subject.kind === "fleet") ||
      right.findings.length - left.findings.length ||
      (right.headline ? gap(right.headline) : 0) - (left.headline ? gap(left.headline) : 0),
  );
}

export interface SegmentLabel {
  /** What the segment is cut by, such as Material. */
  dimension: string;
  /** The segment's value, such as PLA or 0.2 mm. */
  value: string;
}

const SEGMENT_DIMENSIONS = {
  Material: "Material",
  Brand: "Brand",
  "Filament profile": "Filament profile",
  "Layer height": "Layer height",
  Infill: "Infill",
  Supports: "Supports",
} as const;

function isSegmentDimension(name: string): name is keyof typeof SEGMENT_DIMENSIONS {
  return name in SEGMENT_DIMENSIONS;
}

/** Reads a segment label such as "Layer height · 0.2" into words. */
export function segmentLabel(label: string): SegmentLabel {
  const separator = label.indexOf(" · ");
  const name = separator === -1 ? "" : label.slice(0, separator);
  const raw = separator === -1 ? label : label.slice(separator + 3);
  if (!isSegmentDimension(name)) return { dimension: uiText("insights.segment"), value: label };
  const number = Number(raw);
  const value =
    name === "Supports"
      ? uiText(raw === "true" ? "On" : "Off")
      : name === "Layer height" && Number.isFinite(number)
        ? `${formatNumber(number, { maximumFractionDigits: 2 })} mm`
        : name === "Infill" && Number.isFinite(number)
          ? `${formatNumber(number, { maximumFractionDigits: 1 })}%`
          : name === "Filament profile"
            ? `#${raw}`
            : raw;
  return { dimension: uiText(SEGMENT_DIMENSIONS[name]), value };
}

export function segmentPhrase(label: string): string {
  const { value } = segmentLabel(label);
  const at = label.indexOf(" · ");
  switch (at === -1 ? "" : label.slice(0, at)) {
    case "Material":
    case "Brand":
      return uiText("insights.withValue", { value });
    case "Filament profile":
      return uiText("insights.withProfile", { value });
    case "Layer height":
      return uiText("insights.atLayers", { value });
    case "Infill":
      return uiText("insights.atInfill", { value });
    case "Supports":
      return uiText(label.endsWith("true") ? "insights.withSupports" : "insights.withoutSupports");
    default:
      return label;
  }
}
