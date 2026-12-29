import { Button } from "@/components/ui/button";
import type { PrinterDiscovery } from "@/lib/api/printer-discovery";
import { useUiLocale } from "@/lib/i18n";

import { usePrinterDiscovery } from "./queries";
import { useLivePrinterDiscovery } from "./use-live-discovery";
import { discoveryText as t } from "./text";

function foundCount(discovery: PrinterDiscovery | undefined): number {
  if (!discovery || discovery.network_mode === "off") return 0;
  return discovery.printers.filter((printer) => !printer.dismissed).length;
}

/** How many printers nearby are not added yet. Nothing at all when there are none. */
export function FoundCount({ onOpen }: { onOpen: () => void }) {
  useUiLocale();
  const count = foundCount(useLivePrinterDiscovery().data);
  if (count === 0) return null;
  return (
    <Button
      type="button"
      size="sm"
      variant="ghost"
      className="text-muted-foreground"
      onClick={onOpen}
    >
      {t("found", { count })}
    </Button>
  );
}

/** The same count beside a link that already leads to the printers. */
export function FoundCountNote() {
  useUiLocale();
  const count = foundCount(usePrinterDiscovery().data);
  if (count === 0) return null;
  return <span className="text-xs text-muted-foreground">{t("found", { count })}</span>;
}
