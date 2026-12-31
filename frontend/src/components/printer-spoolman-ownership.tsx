import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { useSpoolmanOwnership } from "@/features/printers/materials";
import { parseApiError } from "@/lib/errors";
import { parseApiInstant } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText, type MessageKey } from "@/lib/locale";
import { spoolmanConsumptionReason } from "@/lib/spoolman-failures";
import type { SpoolmanOwnership } from "@/types/spoolman";

const ownershipLabels = {
  native: "spoolman.ownership.native",
  printstash: "spoolman.ownership.printstash",
  disabled: "spoolman.ownership.disabled",
  unknown: "spoolman.ownership.unknown",
} satisfies Record<SpoolmanOwnership["owner"], MessageKey>;

export function PrinterSpoolmanOwnership({
  printerId,
  session,
}: {
  printerId: number;
  session: number;
}) {
  const locale = useUiLocale();
  const query = useSpoolmanOwnership(printerId, session);
  const status = parseApiError(query.error).status;
  const denied = status === 401 || status === 403 || status === 404;
  const result = denied ? undefined : query.data;
  const expiresAt = parseApiInstant(result?.fresh_until)?.getTime();
  const [expiredObservation, setExpiredObservation] = useState<number>();

  useEffect(() => {
    if (expiresAt === undefined) return;
    const timer = window.setTimeout(
      () => setExpiredObservation(expiresAt),
      Math.max(expiresAt - Date.now(), 0),
    );
    return () => window.clearTimeout(timer);
  }, [expiresAt]);

  const observedAt = parseApiInstant(result?.observed_at);
  const stale = expiresAt === undefined || expiresAt === expiredObservation || query.isError;

  return (
    <div className="printer-sections-body flex flex-wrap items-start justify-between gap-3 border-t border-border">
      <div className="min-w-0 grow basis-48 space-y-1">
        <h3 className="text-sm font-semibold">{uiText("spoolman.ownership.title")}</h3>
        <div role="status" className="space-y-1 text-xs text-muted-foreground">
          {result ? (
            <>
              <p>
                {stale
                  ? uiText("spoolman.ownership.stale", {
                      owner: uiText(ownershipLabels[result.owner]),
                    })
                  : uiText(ownershipLabels[result.owner])}
                {" · "}
                {spoolmanConsumptionReason(result.reason)}
              </p>
              {observedAt && (
                <p>
                  {uiText("spoolman.ownership.checked", {
                    time: new Intl.DateTimeFormat(locale, {
                      dateStyle: "medium",
                      timeStyle: "medium",
                    }).format(observedAt),
                  })}
                </p>
              )}
            </>
          ) : !query.isError && !query.isFetching ? (
            <p>{uiText("spoolman.ownership.unchecked")}</p>
          ) : null}
        </div>
        {query.isError && (
          <p role="alert" className="text-xs text-destructive">
            {uiText(denied ? "spoolman.ownership.denied" : "spoolman.ownership.failed")}
          </p>
        )}
      </div>
      <Button
        type="button"
        className="h-auto min-h-8 max-w-full whitespace-normal"
        size="sm"
        variant="outline"
        disabled={denied}
        loading={query.isFetching}
        onClick={() => void query.refetch({ cancelRefetch: false })}
      >
        {uiText("spoolman.ownership.check")}
      </Button>
    </div>
  );
}
