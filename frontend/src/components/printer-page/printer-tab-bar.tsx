import { TabBar } from "@/components/ui/tabs";
import { uiText } from "@/lib/locale";
import type { PrinterRead } from "@/types";
import type { PrinterCameras } from "./use-printer-cameras";
import type { PrinterTab, PrinterTabs } from "./use-printer-tabs";

function offeredTabs({ access, provider }: PrinterRead, cameras: PrinterCameras) {
  const tabs: { key: PrinterTab; label: string }[] = [
    { key: "status", label: uiText("Status") },
    { key: "telemetry", label: uiText("Telemetry") },
  ];
  if (access.can_view) tabs.push({ key: "energy", label: uiText("energy.title") });
  tabs.push({ key: "files", label: uiText("Files") }, { key: "jobs", label: uiText("Jobs") });
  if (access.can_print || access.can_admin)
    tabs.push({ key: "materials", label: uiText("Materials & maintenance") });
  if (provider === "moonraker" && access.can_admin)
    tabs.push({ key: "config", label: uiText("Config") });
  if (cameras.canView) tabs.push({ key: "cameras", label: uiText("Cameras") });
  if (access.can_admin) tabs.push({ key: "diagnostics", label: uiText("Diagnostics") });
  if (access.can_admin || cameras.canManage)
    tabs.push({ key: "settings", label: uiText("Settings") });
  return tabs;
}

/** The sections this account may open, given its grants and what the provider supports. */
export function PrinterTabBar({
  printer,
  cameras,
  tabs,
}: {
  printer: PrinterRead;
  cameras: PrinterCameras;
  tabs: PrinterTabs;
}) {
  return (
    <div>
      <TabBar
        variant="framed"
        overflowLabel={uiText("More tabs")}
        tabs={offeredTabs(printer, cameras)}
        active={tabs.active === "maintenance" ? "materials" : tabs.active}
        onChange={tabs.open}
        className="w-fit"
      />
    </div>
  );
}
