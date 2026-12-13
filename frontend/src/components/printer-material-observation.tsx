import { parseApiInstant } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { MaterialSlotRead } from "@/types";

export function SlotObservationTime({ value }: { value: string | null | undefined }) {
  const locale = useUiLocale();
  const observedAt = parseApiInstant(value);
  return observedAt ? (
    <time dateTime={observedAt.toISOString()}>{observedAt.toLocaleString(locale)}</time>
  ) : (
    uiText("materials.slotObservationUnknown")
  );
}

export function MoonrakerSpoolReference({
  slot,
}: {
  slot: Pick<MaterialSlotRead, "external_spool_id" | "observed_at" | "stale">;
}) {
  if (slot.external_spool_id == null) return null;

  return (
    <p className="min-w-0 wrap-anywhere text-xs text-muted-foreground">
      <span>{uiText("materials.moonrakerSpoolReference", { number: slot.external_spool_id })}</span>
      {" · "}
      <SlotObservationTime value={slot.observed_at} />
      {slot.stale && ` · ${uiText("Stale")}`}
    </p>
  );
}
