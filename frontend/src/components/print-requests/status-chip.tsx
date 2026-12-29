import { Chip, type ChipProps } from "@/components/ui/chip";
import { printRequestStatusLabel } from "@/lib/print-request-status";
import type { PrintRequestStatus } from "@/types/sharing";

const TONES = {
  received: "warning",
  accepted: "neutral",
  printing: "neutral",
  ready: "success",
  declined: "destructive",
} as const satisfies Record<PrintRequestStatus, ChipProps["tone"]>;

export function PrintRequestChip({ status }: { status: PrintRequestStatus }) {
  return (
    <Chip tone={TONES[status]} className="shrink-0">
      {printRequestStatusLabel(status)}
    </Chip>
  );
}
