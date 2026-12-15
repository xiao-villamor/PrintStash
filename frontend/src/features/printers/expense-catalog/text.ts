import { currentLocale, type MessageKey, uiText, type MessageValues } from "@/lib/locale";
import type { ExpenseCategory, ExpenseScope } from "@/lib/api/attempt-receipts";

export type CatalogMessage = {
  [K in MessageKey]: K extends `expenseCatalog.${infer Name}` ? Name : never;
}[MessageKey];
export function catalogText(key: CatalogMessage, values?: MessageValues) {
  return uiText(`expenseCatalog.${key}`, values);
}

export const expenseScopes = [
  "attempt",
  "piece",
  "lot",
  "shipment",
  "period",
] as const satisfies readonly ExpenseScope[];
export const expenseCategories = [
  "consumable",
  "hardware",
  "labor",
  "licensing",
  "packaging",
  "shipping",
  "overhead",
  "commission",
  "custom",
] as const satisfies readonly ExpenseCategory[];

/**
 * A period as the days it covers. Periods are stored with an exclusive end;
 * one that runs from local midnight to local midnight reads as whole days,
 * last day included. Any other bounds keep their times so nothing is hidden.
 */
export function periodSpan(startsAt: string, endsAt: string) {
  const start = new Date(startsAt);
  const end = new Date(endsAt);
  const midnight = (value: Date) =>
    value.getHours() === 0 && value.getMinutes() === 0 && value.getSeconds() === 0;
  if (midnight(start) && midnight(end) && end > start) {
    const last = new Date(end);
    last.setDate(last.getDate() - 1);
    return new Intl.DateTimeFormat(currentLocale(), { dateStyle: "medium" }).formatRange(
      start,
      last < start ? start : last,
    );
  }
  return new Intl.DateTimeFormat(currentLocale(), {
    dateStyle: "medium",
    timeStyle: "short",
  }).formatRange(start, end);
}

export function expenseDate(value: string) {
  return new Intl.DateTimeFormat(currentLocale(), {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}
