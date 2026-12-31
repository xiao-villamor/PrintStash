import type { ReportMessage } from "./text";

/** The cost report's views. They share one report and one period. */
export const REPORT_VIEWS = ["summary", "prints", "trends", "records"] as const;
export type ReportView = (typeof REPORT_VIEWS)[number];

export const reportViewLabel = {
  summary: "viewSummary",
  prints: "viewPrints",
  trends: "viewTrends",
  records: "viewRecords",
} as const satisfies Record<ReportView, ReportMessage>;

/** The view a link asks for; a link without one opens the summary. */
export function reportView(params: URLSearchParams): ReportView {
  return REPORT_VIEWS.find((view) => view === params.get("report")) ?? "summary";
}
