import { Button } from "@/components/ui/button";
import {
  formatReservationGrams,
  ReservationReplacementGuidance,
  ReservationStockLine,
  reservationReasonLabel,
} from "@/components/reservation-stock";
import { spoolIdentityLabel } from "@/features/printers/spool-display";
import {
  useReservationObservationExpiry,
  type useReservationPreview,
} from "@/features/printers/spool-reservations";
import { parseApiError } from "@/lib/errors";
import { formatNumber } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

/** The forecast belongs to this draft. The existing spool picker owns changes. */
export function ComposerReservationPreview({
  query,
  printer,
  group,
}: {
  query: Pick<
    ReturnType<typeof useReservationPreview>,
    "data" | "error" | "isError" | "isFetching" | "refetch"
  >;
  printer: (id: number) => string | undefined;
  group: string | null;
}) {
  const locale = useUiLocale();
  const expired = useReservationObservationExpiry(query.data?.observation);

  if (query.isFetching) {
    return (
      <p role="status" className="text-xs text-muted-foreground">
        {uiText("Checking…")}
      </p>
    );
  }
  if (query.isError && [401, 403].includes(parseApiError(query.error).status)) return null;
  if (query.isError || expired || query.data?.observation.state === "unavailable") {
    return (
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <p role="status" className="text-warning">
          {uiText(
            expired ? "reservations.previewExpired" : "reservations.reason.inventoryUnavailable",
          )}
        </p>
        <Button type="button" variant="outline" size="sm" onClick={() => void query.refetch()}>
          {uiText("library.checkAgain")}
        </Button>
      </div>
    );
  }
  const decision = query.data;
  if (!decision || decision.state === "no_plan") return null;
  const printerName =
    decision.printer_id === null
      ? null
      : (printer(decision.printer_id) ??
        uiText("Printer {value1}", { value1: formatNumber(decision.printer_id) }));
  const position = [
    decision.plate_index === null
      ? null
      : uiText("Plate {plate}", { plate: formatNumber(decision.plate_index) }),
    decision.first_short_copy === null || decision.quantity === 1
      ? null
      : uiText("reservations.copy", { copy: formatNumber(decision.first_short_copy) }),
    printerName || group || uiText("Unassigned"),
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <div className="space-y-2 border-t border-border pt-2">
      {decision.reason && (decision.state !== "shortage" || decision.rolls.length === 0) && (
        <p className="text-xs text-warning" role="status">
          {position} · {reservationReasonLabel(decision.reason)}
        </p>
      )}
      {decision.rolls.map((roll) => {
        const demand =
          roll.demand_g && Number(roll.demand_g) > 0
            ? formatReservationGrams(roll.demand_g, locale)
            : null;
        return (
          <div className="space-y-1" key={roll.stock.spool_id}>
            {roll.shortage_g !== null && (
              <p role="status" className="text-sm font-medium text-warning">
                {position} ·{" "}
                {uiText("reservations.shortage", {
                  grams: formatReservationGrams(roll.shortage_g, locale),
                })}
              </p>
            )}
            {decision.rolls.length > 1 && (
              <p className="text-xs font-medium">
                {spoolIdentityLabel(roll.stock.spool_id, roll.stock.name)}
              </p>
            )}
            <ReservationStockLine stock={roll.stock} />
            {demand && (
              <p className="text-xs text-muted-foreground">
                {uiText("reservations.demand", { grams: demand })}
              </p>
            )}
            <ReservationReplacementGuidance roll={roll} destination={printerName} />
          </div>
        );
      })}
    </div>
  );
}
