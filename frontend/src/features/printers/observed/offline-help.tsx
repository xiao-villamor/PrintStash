import { Button } from "@/components/ui/button";
import { parseApiInstant } from "@/lib/format";
import { currentLocale } from "@/lib/locale";
import type { PrinterRead } from "@/types";
import { useObservedText } from "./text";

/** Since when nothing is heard from this printer, and where the reason is found. */
export function OfflineHelp({
  printer,
  openDiagnostics,
}: {
  printer: PrinterRead;
  openDiagnostics?: () => void;
}) {
  const t = useObservedText();
  if (!t) return null;
  const lastSeen = parseApiInstant(printer.last_seen_at);
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-2 text-sm">
      <p className="min-w-0 break-words">
        {lastSeen
          ? t("offline.lost", { when: lastSeen.toLocaleString(currentLocale()) })
          : t("offline.never")}
      </p>
      {openDiagnostics && (
        <Button size="xs" variant="outline" onClick={openDiagnostics}>
          {t("offline.why")}
        </Button>
      )}
    </div>
  );
}
