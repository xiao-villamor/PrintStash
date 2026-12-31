import { useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";

import { PrintPhotoDialog, PrintPhotoThumbnail } from "@/features/printers/outcomes";
import { parseApiInstant } from "@/lib/format";
import { currentLocale, uiText } from "@/lib/locale";
import { pastFailureAlertsOptions } from "./queries";

function alertDate(value: string) {
  return (
    parseApiInstant(value)?.toLocaleString(currentLocale(), {
      dateStyle: "medium",
      timeStyle: "short",
    }) ?? value
  );
}

/** What was suspected about a print, kept with it after somebody answered. */
export function PastFailureAlerts({
  printerId,
  jobId,
  title,
}: {
  printerId: number;
  jobId: number;
  title: string;
}) {
  const id = useId();
  const [openId, setOpenId] = useState<number | null>(null);
  const { data = [], isError } = useQuery(pastFailureAlertsOptions(printerId, jobId));
  if (isError)
    return (
      <p className="mt-3 text-xs text-muted-foreground">
        {uiText("failureAlerts.past.unavailable")}
      </p>
    );
  if (data.length === 0) return null;
  const name = uiText("failureAlerts.past.photo", { title });
  const alerts = data.map((alert) => ({
    ...alert,
    photo: { path: alert.path, title: name, finishedAt: alert.raised_at },
  }));
  return (
    <section aria-labelledby={id} className="mt-3">
      <h4 id={id} className="text-xs font-semibold">
        {uiText("failureAlerts.past.title")}
      </h4>
      <ul className="mt-2 space-y-2">
        {alerts.map((alert) => (
          <li key={alert.id} className="flex items-start gap-3 text-xs text-muted-foreground">
            <PrintPhotoThumbnail photo={alert.photo} onOpen={() => setOpenId(alert.id)} />
            <div className="min-w-0 space-y-0.5">
              <p>{uiText("failureAlerts.past.raised", { date: alertDate(alert.raised_at) })}</p>
              {alert.closed_at && alert.state === "dismissed" && (
                <p>
                  {uiText("failureAlerts.past.dismissed", { date: alertDate(alert.closed_at) })}
                </p>
              )}
              {alert.closed_at && alert.state === "ended" && (
                <p>{uiText("failureAlerts.past.ended", { date: alertDate(alert.closed_at) })}</p>
              )}
            </div>
          </li>
        ))}
      </ul>
      <PrintPhotoDialog
        photo={alerts.find((alert) => alert.id === openId)?.photo ?? null}
        alt={name}
        onClose={() => setOpenId(null)}
      />
    </section>
  );
}
