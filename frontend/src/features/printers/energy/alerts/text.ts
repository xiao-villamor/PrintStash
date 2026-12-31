import { uiText, type MessageKey, type MessageValues } from "@/lib/locale";
type AlertMessage = {
  [K in MessageKey]: K extends `energyAlerts.${infer Name}` ? Name : never;
}[MessageKey];
export function alertText(key: AlertMessage, values?: MessageValues) {
  return uiText(`energyAlerts.${key}`, values);
}
