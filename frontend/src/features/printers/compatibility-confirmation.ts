import type { ApiError } from "@/lib/errors";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import type { CompatibilityRead } from "@/types";
import type { CompatibilityPrinterRead } from "@/types/printers";

const SLICED_FOR_OTHER_MACHINE = "sliced_for_other_machine";

export type ReviewedMismatch = CompatibilityPrinterRead & {
  compatibility_confirmation: string;
  sliced_for: string | null;
};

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
    mismatches.push({
      ...printer,
      compatibility_confirmation: confirmation,
      sliced_for: report.sliced_for ?? null,
    });
  }
  return mismatches;
}

/** The machine a file names when it belongs to another printer here, and it differs from these. */
export function otherMachine(report: Pick<CompatibilityRead, "sliced_for" | "printers">) {
  const differs = report.printers.some((row) => row.reasons.includes(SLICED_FOR_OTHER_MACHINE));
  return differs ? (report.sliced_for ?? null) : null;
}

/** What a print that does not fit its printer is told before anything is asked. */
export function mismatchText(report: CompatibilityRead): string {
  const machine = otherMachine(report);
  return machine
    ? uiText("mismatch.machineRefused", { machine })
    : uiText(
        "The selected G-code material or nozzle does not match the printer’s known loaded state. Continuing records an audited override. Color differences alone do not block printing.",
      );
}

/** What a person is asked before a print that does not fit its printer. */
export function mismatchReviewCopy(mismatches: readonly ReviewedMismatch[]) {
  const machine = otherMachine({
    sliced_for: mismatches[0]?.sliced_for,
    printers: [...mismatches],
  });
  return machine
    ? {
        title: uiText("mismatch.machineTitle", { machine }),
        description: uiText("mismatch.machineDescription"),
      }
    : {
        title: uiText("Print with a known material mismatch?"),
        description: uiText(
          "The selected G-code material or nozzle does not match the printer’s known loaded state. Continuing records an audited override. Color differences alone do not block printing.",
        ),
      };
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
      if (mismatch.reasons.includes(SLICED_FOR_OTHER_MACHINE) && mismatch.sliced_for)
        facts.push(uiText("ready.check.sliced_for_other", { machine: mismatch.sliced_for }));
      if (mismatch.reasons.includes("nozzle_diameter_mismatch")) facts.push(uiText("Nozzle"));
      if (mismatch.reasons.includes("material_type_mismatch")) {
        const materials = mismatch.missing_materials.join(", ");
        facts.push(materials ? `${uiText("Material")} · ${materials}` : uiText("Material"));
      }
      return { key: mismatch.printer_id, text: facts.join(" · ") };
    }),
  ];
}
