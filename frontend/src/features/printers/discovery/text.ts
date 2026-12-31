import { uiText, type MessageKey, type MessageValues } from "@/lib/locale";

export const RANGE_EXAMPLE = "192.168.1.0/24";

export const NETWORK_GUIDE =
  "https://github.com/xiao-villamor/PrintStash/blob/main/docs/deployment.md#printer-discovery-and-host-networking";

type DiscoveryMessage = {
  [K in MessageKey]: K extends `printerDiscovery.${infer Name}` ? Name : never;
}[MessageKey];

export function discoveryText(key: DiscoveryMessage, values?: MessageValues) {
  return uiText(`printerDiscovery.${key}`, values);
}
