import type { ApiError } from "@/lib/errors";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import type { CompatibilityRead } from "@/types";
import type { CompatibilityPrinterRead } from "@/types/printers";

export type ReviewedMismatch = CompatibilityPrinterRead & { compatibility_confirmation: string };

export function reviewedMismatches(
  report: CompatibilityRead,
  fileId: number,
  printerIds: readonly number[],
): ReviewedMismatch[] | null {
  if (report.file_id !== fileId || report.printers.length !== printerIds.length) return null;
  const remaining = new Set(printerIds);
  const mismatches: ReviewedMismatch[] = [];
  for (const printer of report.printers) {
    if (!remaining.delete(printer.printer_id)) return null;
    if (printer.verdict !== "mismatch") continue;
    const confirmation = printer.compatibility_confirmation;
    if (confirmation?.length !== 64 || !/^[0-9a-f]+$/.test(confirmation)) return null;
    mismatches.push({ ...printer, compatibility_confirmation: confirmation });
  }
  return mismatches;
}

export function compatibilityConfirmationRequired(error: ApiError): boolean {
  return error.status === 409 && error.code === "material_mismatch_confirmation_required";
}

export function mismatchReviewFacts(
  revision: string,
  plate: number | null,
  mismatches: readonly ReviewedMismatch[],
  printerName: (id: number) => string | undefined,
) {
  return [
    {
      key: "revision",
      text:
        plate == null
          ? revision
          : `${revision} · ${uiText("Plate {plate}", { plate: formatNumber(plate) })}`,
    },
    ...mismatches.map((mismatch) => {
      const facts = [
        printerName(mismatch.printer_id) ??
          uiText("Printer {value1}", { value1: formatNumber(mismatch.printer_id) }),
      ];
      if (mismatch.reasons.includes("nozzle_diameter_mismatch")) facts.push(uiText("Nozzle"));
      if (mismatch.reasons.includes("material_type_mismatch")) {
        const materials = mismatch.missing_materials.join(", ");
        facts.push(materials ? `${uiText("Material")} · ${materials}` : uiText("Material"));
      }
      return { key: mismatch.printer_id, text: facts.join(" · ") };
    }),
  ];
}
