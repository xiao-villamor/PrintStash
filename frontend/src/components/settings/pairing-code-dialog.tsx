import { Copy } from "lucide-react";
import { useEffect, useEffectEvent, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { WaitingStatus } from "@/components/settings/waiting-status";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Modal } from "@/components/ui/modal";
import { copyText } from "@/lib/clipboard";
import { userMessage } from "@/lib/errors";
import { parseApiInstant } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import {
  browserDevicesOptions,
  useBrowserDeviceCommands,
  type BrowserPairingsTransport,
} from "@/lib/queries/settings-browsers";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import type { BrowserDeviceRead, BrowserPairingCreateRead } from "@/types";

const PAIRING_POLL_MS = 3000;

function HandoverRow({
  label,
  value,
  copyLabel,
  spent = false,
  action,
}: {
  label: string;
  value: string;
  copyLabel: string;
  spent?: boolean;
  action?: ReactNode;
}) {
  return (
    <div className="flex items-center gap-3 rounded-md border border-border bg-background p-3 ps-5">
      <div className="min-w-0 flex-1">
        <p className="text-field text-muted-foreground">{label}</p>
        <code
          className={cn("break-all", spent ? "text-muted-foreground line-through" : "select-all")}
        >
          {value}
        </code>
      </div>
      {action || (
        <Button
          variant="outline"
          size="sm"
          aria-label={copyLabel}
          onClick={() =>
            void copyText(value).then(
              () => toast.success(uiText("Copied")),
              () => toast.error(uiText("Could not copy.")),
            )
          }
        >
          <Copy className="size-3.5" aria-hidden />
          {uiText("Copy")}
        </Button>
      )}
    </div>
  );
}

/** A code for a browser that is not this one, live until a browser claims it. */
export function PairingCodeDialog({
  api,
  known,
  onClose,
  onConnectHere,
}: {
  api?: BrowserPairingsTransport;
  known: readonly BrowserDeviceRead[];
  onClose: () => void;
  onConnectHere?: () => void;
}) {
  const { t } = useI18n();
  const commands = useBrowserDeviceCommands(api);
  const [pairing, setPairing] = useState<BrowserPairingCreateRead | null>(null);
  const [expired, setExpired] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [before] = useState(() => new Set(known.map((device) => device.id)));
  const waiting = pairing !== null && !expired;
  const devices = useQuery({
    ...browserDevicesOptions(api),
    refetchInterval: waiting ? PAIRING_POLL_MS : false,
  });
  const claimed = waiting ? devices.data?.find((device) => !before.has(device.id)) : undefined;

  function request() {
    const session = getSessionVersion();
    void commands.pair(session).then(setPairing, (cause: unknown) => {
      const disposed = cause instanceof DOMException && cause.name === "AbortError";
      if (!disposed && session === getSessionVersion()) setError(cause);
    });
  }

  function renew() {
    setError(null);
    setExpired(false);
    setPairing(null);
    request();
  }

  const start = useEffectEvent(request);
  useEffect(() => start(), []);

  const finish = useEffectEvent((name: string) => {
    toast.success(t("settings.browserConnected", { name }));
    onClose();
  });
  const claimedName = claimed?.name;
  useEffect(() => {
    if (claimedName !== undefined) finish(claimedName);
  }, [claimedName]);

  const expiresAt = pairing ? parseApiInstant(pairing.expires_at)?.getTime() : undefined;
  useEffect(() => {
    if (expiresAt === undefined) return;
    const timer = window.setTimeout(() => setExpired(true), expiresAt - Date.now());
    return () => window.clearTimeout(timer);
  }, [expiresAt]);

  return (
    <Modal
      open
      onClose={onClose}
      title={uiText("Connect another browser")}
      description={uiText(
        "In the other browser, open the extension, then enter this address and this code.",
      )}
      className="settings-dialog sm:max-w-130"
      footer={
        <>
          {onConnectHere && (
            <Button variant="ghost" className="sm:me-auto" onClick={onConnectHere}>
              {uiText("Connect this browser instead")}
            </Button>
          )}
          <Button variant="outline" onClick={onClose}>
            {uiText("Close")}
          </Button>
        </>
      }
    >
      {error !== null ? (
        <ErrorState
          layout="inline"
          title={uiText("The code could not be created.")}
          message={userMessage(error)}
          onRetry={() => renew()}
        />
      ) : pairing === null || expiresAt === undefined ? (
        <p role="status" className="py-4 text-sm text-muted-foreground">
          {uiText("Creating a code…")}
        </p>
      ) : (
        <div className="grid gap-3">
          <HandoverRow
            label={uiText("Address")}
            value={window.location.origin}
            copyLabel={uiText("Copy address")}
          />
          <HandoverRow
            label={uiText("Code")}
            value={pairing.code}
            copyLabel={uiText("Copy code")}
            spent={expired}
            action={
              expired && (
                <Button variant="outline" size="sm" onClick={() => renew()}>
                  {uiText("New code")}
                </Button>
              )
            }
          />
          {expired ? (
            <p role="status" className="text-sm text-muted-foreground">
              {uiText("This code expired. Create a new one to continue.")}
            </p>
          ) : (
            <WaitingStatus expiresAt={expiresAt}>
              {uiText("Waiting for the other browser")}
            </WaitingStatus>
          )}
        </div>
      )}
    </Modal>
  );
}
