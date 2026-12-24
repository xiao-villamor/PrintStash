import { Copy } from "lucide-react";
import { useEffect, useEffectEvent, useRef, useState } from "react";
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
import type { BrowserDeviceRead, BrowserPairingCreateRead } from "@/types";

const PAIRING_POLL_MS = 3000;

/** A code for a browser that is not this one, live until a browser claims it. */
export function PairingCodeDialog({
  api,
  known,
  onClose,
  onConnectHere,
}: {
  api?: BrowserPairingsTransport;
  /** The browsers paired before this code existed. */
  known: readonly BrowserDeviceRead[];
  onClose: () => void;
  /** Leave the code and connect the browser this page is open in. */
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

  async function create() {
    setError(null);
    setExpired(false);
    setPairing(null);
    const session = getSessionVersion();
    try {
      setPairing(await commands.pair(session));
    } catch (cause) {
      if (session === getSessionVersion()) setError(cause);
    }
  }

  const started = useRef(false);
  const start = useEffectEvent(() => void create());
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    start();
  }, []);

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
        "In the other browser, open the extension, enter this PrintStash address and paste the code.",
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
          onRetry={() => void create()}
        />
      ) : pairing === null || expiresAt === undefined ? (
        <p role="status" className="py-4 text-sm text-muted-foreground">
          {uiText("Creating a code…")}
        </p>
      ) : (
        <div className="grid gap-3">
          <div className="flex items-center gap-3 rounded-md border border-border bg-background p-3 ps-5">
            <code
              className={
                expired
                  ? "min-w-0 flex-1 break-all text-muted-foreground line-through"
                  : "min-w-0 flex-1 select-all break-all"
              }
            >
              {pairing.code}
            </code>
            {expired ? (
              <Button variant="outline" size="sm" onClick={() => void create()}>
                {uiText("New code")}
              </Button>
            ) : (
              <Button
                variant="outline"
                size="sm"
                onClick={() =>
                  void copyText(pairing.code).then(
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
