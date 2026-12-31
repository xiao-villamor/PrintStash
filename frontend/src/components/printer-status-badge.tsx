import { Chip, type ChipProps } from "@/components/ui/chip";
import { useUiLocale } from "@/lib/i18n";
import { knownUiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { PrinterStatus } from "@/types";

export type PrinterBadgeStatus = PrinterStatus | "busy";

const STATUS_TONE = {
  ready: "success",
  printing: "active",
  busy: "active",
  paused: "warning",
  offline: "warning",
  error: "destructive",
  unknown: "neutral",
} as const satisfies Record<PrinterBadgeStatus, ChipProps["tone"]>;

export function PrinterStatusBadge({ status }: { status: PrinterBadgeStatus }) {
  useUiLocale();
  return (
    <Chip
      tone={STATUS_TONE[status]}
      className={cn(
        "shrink-0 capitalize",
        status === "offline" && "border-warning/40 text-warning",
        status === "error" && "border-destructive/40 text-destructive",
      )}
    >
      {knownUiText(status)}
    </Chip>
  );
}
