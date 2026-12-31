import { COST_REPORT_MAX_DAYS } from "@/lib/api/cost-reports";
import { parseDay } from "@/lib/calendar-days";
import { firstReportDay } from "@/lib/report-period";
import {
  currentLocale,
  type MessageKey,
  isMessageKey,
  uiText,
  type MessageValues,
} from "@/lib/locale";

export type ReportMessage = {
  [K in MessageKey]: K extends `costReports.${infer Name}` ? Name : never;
}[MessageKey];
export function reportText(key: ReportMessage, values?: MessageValues) {
  return uiText(`costReports.${key}`, values);
}

function hasLabel(key: string): key is ReportMessage {
  return isMessageKey(`costReports.${key}`);
}

export function label(key: string) {
  return hasLabel(key) ? reportText(key) : key;
}

/** Why a period cannot be read; a long one names the first date that would fit. */
export function periodError(
  error: "invalidCurrency" | "invalidDates" | "rangeLimit",
  through: string,
) {
  if (error !== "rangeLimit") return reportText(error);
  const day = new Intl.DateTimeFormat(currentLocale(), { dateStyle: "medium" });
  return reportText("rangeLimit", {
    limit: COST_REPORT_MAX_DAYS,
    date: day.format(parseDay(firstReportDay(through))),
  });
}
