import { type MessageKey, uiText, type MessageValues } from "@/lib/locale";

export type LotMessage = {
  [K in MessageKey]: K extends `costLots.${infer Name}` ? Name : never;
}[MessageKey];
export function lotText(key: LotMessage, values?: MessageValues) {
  return uiText(`costLots.${key}`, values);
}
