import { type MessageKey, isMessageKey, uiText, type MessageValues } from "@/lib/locale";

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
