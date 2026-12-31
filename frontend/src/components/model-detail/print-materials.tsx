import { lazy, Suspense } from "react";
import { useFilamentNeeds } from "./use-filament-needs";
import type { PrinterRead } from "@/types";

const FilamentNeeds = lazy(() =>
  import("@/components/filament-needs").then((module) => ({ default: module.FilamentNeeds })),
);
const PrinterRecordedSlots = lazy(() =>
  import("@/components/printer-recorded-slots").then((module) => ({
    default: module.PrinterRecordedSlots,
  })),
);

export function PrintFilaments({
  printer,
  ...selection
}: { printer: PrinterRead } & Omit<Parameters<typeof useFilamentNeeds>[0], "printerId">) {
  const read = useFilamentNeeds({ ...selection, printerId: printer.id });
  return (
    <Suspense fallback={null}>
      <FilamentNeeds read={read} printerId={printer.id} />
    </Suspense>
  );
}

export function PrintSlots({ printer }: { printer: PrinterRead | undefined }) {
  if (!printer) return null;
  return (
    <Suspense fallback={null}>
      <PrinterRecordedSlots key={printer.id} printerId={printer.id} />
    </Suspense>
  );
}
