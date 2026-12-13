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

export function expenseDate(value: string) {
  return new Intl.DateTimeFormat(currentLocale(), {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}
