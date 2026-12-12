import { parseApiInstant } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { MaterialSlotRead } from "@/types";

export function MoonrakerSpoolReference({
  slot,
}: {
  slot: Pick<MaterialSlotRead, "external_spool_id" | "observed_at" | "stale">;
}) {
  const locale = useUiLocale();
  if (slot.external_spool_id == null) return null;
  const observedAt = parseApiInstant(slot.observed_at);

  return (
    <p className="min-w-0 wrap-anywhere text-xs text-muted-foreground">
      <span>{uiText("materials.moonrakerSpoolReference", { number: slot.external_spool_id })}</span>
      {" · "}
      {observedAt ? (
        <time dateTime={observedAt.toISOString()}>{observedAt.toLocaleString(locale)}</time>
      ) : (
        uiText("materials.slotObservationUnknown")
      )}
      {slot.stale && ` · ${uiText("Stale")}`}
    </p>
  );
}
