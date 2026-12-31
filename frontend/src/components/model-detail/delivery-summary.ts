import { uiText } from "@/lib/locale";

/** “Rev 3 · Plate 02 → Voron”, read before a print is sent. */
export function deliverySummary({
  revision,
  plate,
  destination,
}: {
  revision: number;
  plate: number | null;
  destination: string;
}): string {
  const revisionText = uiText("Rev {value1}", { value1: String(revision) });
  const plateText =
    plate !== null && uiText("Plate {value1}", { value1: String(plate).padStart(2, "0") });
  const what = [revisionText, plateText].filter(Boolean).join(" · ");
  return `${what} → ${destination}`;
}
