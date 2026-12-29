import type { PrinterProvider } from "@/types";
import type { ObservedMessage } from "../text";

type Remedy = Extract<ObservedMessage, `remedy.${string}`>;

const REMEDIES = {
  printer_host_unresolved: "remedy.printer_host_unresolved",
  printer_mdns_host_unresolved: "remedy.printer_mdns_host_unresolved",
  printer_unreachable: "remedy.printer_unreachable",
  printer_port_closed: "remedy.printer_port_closed",
  printer_file_port_closed: "remedy.printer_file_port_closed",
  provider_credentials_missing: "remedy.provider_credentials_missing",
  provider_authentication_failed: "remedy.provider_authentication_failed",
  bambu_serial_mismatch: "remedy.bambu_serial_mismatch",
  bambu_developer_mode_off: "remedy.bambu_developer_mode_off",
  provider_timeout: "remedy.provider_timeout",
  provider_transport_error: "remedy.provider_transport_error",
  provider_invalid_response: "remedy.provider_invalid_response",
  provider_endpoint_not_supported: "remedy.provider_endpoint_not_supported",
  provider_storage_unavailable: "remedy.provider_storage_unavailable",
  printer_offline: "remedy.printer_offline",
} as const satisfies Record<string, Remedy>;

function isExplained(code: string): code is keyof typeof REMEDIES {
  return Object.hasOwn(REMEDIES, code);
}

/** What the operator can do about a failed check. A code without its own advice asks for help. */
export function remedy(code: string, provider: PrinterProvider): Remedy {
  if (code === "provider_authentication_failed" && provider === "bambu_lan")
    return "remedy.bambu_access_code";
  return isExplained(code) ? REMEDIES[code] : "remedy.other";
}
