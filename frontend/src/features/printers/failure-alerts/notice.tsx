import { useEffect, useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Camera } from "lucide-react";

import { formatDateTime } from "@/components/settings/settings-format";
import { Button } from "@/components/ui/button";
import type { FailureAlert, FailureWatchStatus } from "@/lib/api/failure-alerts";
import { userMessage } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";
import {
  failureAlertPhotoOptions,
  printerFailureAlertsOptions,
  usePrinterFailureAlertCommands,
} from "./queries";

const NOT_WATCHING: readonly FailureWatchStatus[] = [
  "no_camera",
  "camera_unavailable",
  "detector_unavailable",
  "delayed",
];

/**
 * Whether the current print is watched, and the alert when it may be failing. An idle
 * printer has neither, so the page of one asks nothing.
 */
export function PrintFailureNotice({
  printer,
  printing,
  canDismiss,
  onOpenCamera,
}: {
  printer: { id: number; name: string };
  printing: boolean;
  canDismiss: boolean;
  onOpenCamera?: () => void;
}) {
  const { t } = useI18n();
  const { data } = useQuery({ ...printerFailureAlertsOptions(printer.id), enabled: printing });
  if (!printing || !data) return null;
  if (data.alert) {
    return (
      <Alert
        key={data.alert.id}
        printer={printer}
        alert={data.alert}
        canDismiss={canDismiss}
        onOpenCamera={onOpenCamera}
      />
    );
  }
  if (data.status === "off" || data.status === "not_configured") return null;
  return (
    <p
      role="status"
      className={cn(
        "text-xs",
        NOT_WATCHING.includes(data.status) ? "text-warning" : "text-muted-foreground",
      )}
    >
      {t(`failureAlerts.status.${data.status}`)}
    </p>
  );
}

function Alert({
  printer,
  alert,
  canDismiss,
  onOpenCamera,
}: {
  printer: { id: number; name: string };
  alert: FailureAlert;
  canDismiss: boolean;
  onOpenCamera?: () => void;
}) {
  const { t } = useI18n();
  const photo = useQuery(failureAlertPhotoOptions(printer.id, alert));
  const { dismiss } = usePrinterFailureAlertCommands(printer.id);
  return (
    <div
      role="alert"
      className="flex flex-wrap items-start gap-4 rounded-md border border-warning p-3"
    >
      {alert.photo_id !== null && (
        <AlertPhoto photo={photo.data ?? null} failed={photo.isError} printer={printer.name} />
      )}
      <div className="min-w-0 flex-1 basis-56 space-y-3">
        <div className="space-y-1">
          <p className="flex items-center gap-2 text-base font-semibold">
            <AlertTriangle className="size-4 shrink-0 text-warning" aria-hidden />
            {t("failureAlerts.alert")}
          </p>
          <p className="text-sm text-muted-foreground">
            {t("failureAlerts.alertHelp", { date: formatDateTime(alert.raised_at) })}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {onOpenCamera && (
            <Button size="sm" variant="outline" onClick={onOpenCamera}>
              <Camera className="size-3.5" aria-hidden />
              {t("failureAlerts.openCamera")}
            </Button>
          )}
          {canDismiss && (
            <Button
              size="sm"
              variant="outline"
              loading={dismiss.isPending}
              onClick={() => dismiss.mutate(alert.id)}
            >
              {t("failureAlerts.notAFailure")}
            </Button>
          )}
        </div>
        {dismiss.isError && (
          <p role="alert" className="text-sm text-destructive">
            {userMessage(dismiss.error)}
          </p>
        )}
      </div>
    </div>
  );
}

function AlertPhoto({
  photo,
  failed,
  printer,
}: {
  photo: Blob | null;
  failed: boolean;
  printer: string;
}) {
  const { t } = useI18n();
  const image = useRef<HTMLImageElement>(null);
  useEffect(() => {
    if (!photo || !image.current) return;
    const url = URL.createObjectURL(photo);
    image.current.src = url;
    return () => URL.revokeObjectURL(url);
  }, [photo]);
  return (
    <div className="grid aspect-video w-72 max-w-full shrink-0 place-items-center overflow-hidden rounded-md bg-preview-image-matte text-sm text-muted-foreground">
      {photo ? (
        <img
          ref={image}
          alt={t("failureAlerts.photo", { printer })}
          className="h-full min-h-0 w-full object-contain"
        />
      ) : (
        failed && t("failureAlerts.photoUnavailable")
      )}
    </div>
  );
}
