import { CheckCircle2, ArrowUpRight } from "lucide-react";
import type { ReactNode } from "react";
import { WaitingStatus } from "@/components/settings/waiting-status";
import { QrCode } from "@/components/qr-code";
import type { TelegramText } from "@/components/settings/telegram/text";
import { useTelegramPairing } from "@/components/settings/telegram/use-telegram-pairing";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Modal } from "@/components/ui/modal";
import { uiText } from "@/lib/locale";
import type { TelegramChatKind } from "@/types/telegram";

function Outcome({ children }: { children: ReactNode }) {
  return (
    <div className="grid justify-items-center gap-3 text-center text-sm text-foreground">
      {children}
    </div>
  );
}

/** A QR code and a link that connect one chat with the bot. */
export function TelegramPairingDialog({
  kind,
  text,
  onClose,
}: {
  kind: TelegramChatKind;
  text: TelegramText;
  onClose: () => void;
}) {
  const { view, renew } = useTelegramPairing(kind, text);

  function body() {
    switch (view.phase) {
      case "creating":
        return (
          <p role="status" className="text-sm text-muted-foreground">
            {uiText("Creating a code…")}
          </p>
        );
      case "failed":
        return (
          <ErrorState
            title={uiText("The code could not be created.")}
            message={view.reason}
            retryLabel={uiText("Retry")}
            onRetry={renew}
          />
        );
      case "waiting":
        return (
          <>
            <QrCode value={view.url} label={text("qr")} className="size-56" />
            <Button asChild>
              <a href={view.url} target="_blank" rel="noopener noreferrer">
                {text("open")}
                <ArrowUpRight className="size-4" aria-hidden />
              </a>
            </Button>
            <WaitingStatus expiresAt={view.expiresAt}>{text("waiting")}</WaitingStatus>
            {view.trouble && (
              <p role="alert" className="text-center text-sm text-destructive">
                {view.trouble}
              </p>
            )}
          </>
        );
      case "expired":
        return (
          <Outcome>
            <p role="status">{text("expired")}</p>
            <Button onClick={renew}>{uiText("New code")}</Button>
          </Outcome>
        );
      case "linked":
        return (
          <Outcome>
            <CheckCircle2 className="size-5 text-success" aria-hidden />
            <p role="status">{text(`linked.${kind}`)}</p>
          </Outcome>
        );
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={text(`connect.${kind}`)}
      description={view.phase === "linked" ? undefined : text(`connect.${kind}.how`)}
      className="settings-dialog sm:max-w-md"
      footer={
        <Button variant={view.phase === "linked" ? "default" : "outline"} onClick={onClose}>
          {uiText(view.phase === "linked" ? "Done" : "Close")}
        </Button>
      }
    >
      <div className="grid min-h-80 content-center justify-items-center gap-4">{body()}</div>
    </Modal>
  );
}
