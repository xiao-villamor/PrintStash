import { parseApiInstant } from "@/lib/format";
import { type MessageKey, uiText, type MessageValues } from "@/lib/locale";

export type TariffMessage = {
  [K in MessageKey]: K extends `energyTariffs.${infer Name}` ? Name : never;
}[MessageKey];
export function tariffText(key: TariffMessage, values?: MessageValues) {
  return uiText(`energyTariffs.${key}`, values);
}

export const weekdays = [
  "monday",
  "tuesday",
  "wednesday",
  "thursday",
  "friday",
  "saturday",
  "sunday",
] as const;

export function effectiveDate(value: string, locale: string) {
  const instant = parseApiInstant(value);
  return (
    instant &&
    new Intl.DateTimeFormat(locale, {
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "numeric",
      second: "numeric",
      timeZone: "UTC",
      timeZoneName: "short",
    }).format(instant)
  );
}
