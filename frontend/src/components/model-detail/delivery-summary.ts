import { uiText } from "@/lib/locale";

/** “Rev 3 · Plate 02 → Voron · Starts Tue 02:00”, read before a print is sent. */
export function deliverySummary({
  revision,
  plate,
  destination,
  start,
}: {
  revision: number;
  plate: number | null;
  destination: string;
  start: string | null;
}): string {
  const revisionText = uiText("Rev {value1}", { value1: String(revision) });
  const plateText =
    plate !== null && uiText("Plate {value1}", { value1: String(plate).padStart(2, "0") });
  const what = [revisionText, plateText].filter(Boolean).join(" · ");
  const when = start && uiText("fleet.start.starts", { when: start });
  return [`${what} → ${destination}`, when].filter(Boolean).join(" · ");
}
