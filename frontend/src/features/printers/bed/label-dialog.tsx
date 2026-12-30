import { Printer } from "lucide-react";
import { createPortal } from "react-dom";

import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { QrCode } from "@/components/qr-code";
import { uiText } from "@/lib/locale";
import type { PrinterRead } from "@/types";
import { bedLabelAddress } from "./address";
import { useBedText, type BedText } from "./text";
import "./label.css";

function BedLabel({ name, url, text }: { name: string; url: string; text: BedText }) {
  return (
    <div className="bed-label">
      <p className="bed-label-name">{name}</p>
      <QrCode value={url} label={text("label.qr", { name })} className="bed-label-code" />
      <p className="bed-label-hint">{text("label.scan")}</p>
    </div>
  );
}

/** Shows a printer's label and prints it alone, without the page behind it. */
export function BedLabelDialog({
  open,
  printer,
  onClose,
}: {
  open: boolean;
  printer: Pick<PrinterRead, "id" | "name">;
  onClose: () => void;
}) {
  const text = useBedText();
  const { url, onlyThisComputer } = bedLabelAddress(printer.id);
  const label = text && <BedLabel name={printer.name} url={url} text={text} />;
  return (
    <>
      <Modal
        open={open}
        onClose={onClose}
        title={uiText("printer.bedLabel")}
        className="sm:max-w-md"
        footer={
          <>
            <Button variant="outline" onClick={onClose}>
              {uiText("Close")}
            </Button>
            <Button disabled={!label} onClick={() => window.print()}>
              <Printer className="size-4" aria-hidden />
              {uiText("Print")}
            </Button>
          </>
        }
      >
        <div className="grid min-h-80 content-start justify-items-center gap-4">
          {label}
          {text && (
            <p className="max-w-full break-all text-center font-mono text-xs text-muted-foreground">
              {url}
            </p>
          )}
          {text && onlyThisComputer && (
            <p role="alert" className="text-pretty text-sm text-warning">
              {text("label.local")}
            </p>
          )}
        </div>
      </Modal>
      {open && label && createPortal(<div className="bed-label-sheet">{label}</div>, document.body)}
    </>
  );
}
