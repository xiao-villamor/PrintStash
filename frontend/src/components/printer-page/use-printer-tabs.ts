import { useCallback, useState } from "react";

import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import type { PrinterRead } from "@/types";
import type { PrinterCameras } from "./use-printer-cameras";

const PRINTER_TABS = [
  "status",
  "telemetry",
  "energy",
  "files",
  "jobs",
  "materials",
  "maintenance",
  "config",
  "diagnostics",
  "cameras",
  "settings",
] as const;
export type PrinterTab = (typeof PRINTER_TABS)[number];

function allowedPrinterTab(
  tab: string | null,
  printer: PrinterRead | null,
  cameras: PrinterCameras,
): PrinterTab {
  const requested = PRINTER_TABS.find((candidate) => candidate === tab);
  switch (requested) {
    case "energy":
      return printer?.access.can_view ? requested : "status";
    case "materials":
      return printer?.access.can_print || printer?.access.can_admin ? requested : "status";
    case "config":
      return printer?.provider === "moonraker" && printer.access.can_admin ? requested : "status";
    case "diagnostics":
    case "maintenance":
      return printer?.access.can_admin ? requested : "status";
    case "settings":
      return printer?.access.can_admin || cameras.canManage ? requested : "status";
    case "cameras":
      return cameras.canView ? requested : "status";
    default:
      return requested ?? "status";
  }
}

/**
 * The open tab, held in the address so it can be shared, bookmarked and stepped back from.
 * Settings stay mounted once opened, so a draft waits while another tab is read.
 */
export function usePrinterTabs(printer: PrinterRead | null, cameras: PrinterCameras) {
  const pathname = usePathname();
  const router = useRouter();
  const searchParams = useSearchParams();
  const requested = searchParams.get("tab");
  const active = allowedPrinterTab(requested, printer, cameras);
  const [settingsVisited, setSettingsVisited] = useState(() => requested === "settings");

  const hrefFor = useCallback(
    (tab: PrinterTab) => {
      const next = new URLSearchParams(searchParams);
      if (tab === "status") next.delete("tab");
      else next.set("tab", tab);
      if (tab !== "config") next.delete("file");
      const query = next.toString();
      return query ? `${pathname}?${query}` : pathname;
    },
    [pathname, searchParams],
  );

  const open = useCallback(
    (tab: PrinterTab) => {
      if (tab === active) return;
      if (tab === "settings") setSettingsVisited(true);
      router.push(hrefFor(tab), { resetScroll: false });
    },
    [active, router, hrefFor],
  );

  return {
    active,
    open,
    hrefFor,
    keepsSettings: settingsVisited || active === "settings",
  };
}

export type PrinterTabs = ReturnType<typeof usePrinterTabs>;
