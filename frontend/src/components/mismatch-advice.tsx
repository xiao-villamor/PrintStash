import { useQuery } from "@tanstack/react-query";
import { mismatchText } from "@/features/printers/compatibility-confirmation";
import { fleetCompatibilityOptions } from "@/features/printers/materials";
import type { checkFleetCompatibility } from "@/lib/api/fleet";

/**
 * Tells a known mismatch while the destination can still change. The command
 * does its own check, so this stays silent when the comparison cannot be read.
 */
export function MismatchAdvice({
  fileId,
  printerId,
  plateIndex,
  read,
  alreadyShown = null,
}: {
  fileId: number;
  printerId: number;
  plateIndex: number | null;
  read?: typeof checkFleetCompatibility;
  alreadyShown?: string | null;
}) {
  const { data, isError } = useQuery(
    fleetCompatibilityOptions(fileId, printerId, plateIndex, read),
  );
  const mismatch = data?.printers.some(
    (printer) => printer.printer_id === printerId && printer.verdict === "mismatch",
  );
  if (isError || !data || !mismatch) return null;
  const text = mismatchText(data);
  if (text === alreadyShown) return null;
  return (
    <p role="status" className="text-sm text-warning wrap-anywhere">
      {text}
    </p>
  );
}
