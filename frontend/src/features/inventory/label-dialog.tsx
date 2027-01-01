import { createPortal } from "react-dom";
import { QrCode } from "@/components/qr-code";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { uiText } from "@/lib/locale";
import type { Spool } from "@/types/inventory";
import { useInventoryText } from "./text";
import "./label.css";

export function SpoolLabelDialog({
  spool,
  open,
  onClose,
}: {
  spool: Spool;
  open: boolean;
  onClose: () => void;
}) {
  const text = useInventoryText();
  const url = new URL("/materials", window.location.origin);
  url.searchParams.set("roll", spool.label_ref);
  const label = (
    <div className="spool-label">
      <QrCode value={url.href} label={text("label")} className="size-full" />
      <div className="min-w-0">
        <p className="font-medium">{text("labelId", { id: String(spool.id) })}</p>
        <p className="my-1 line-clamp-2 text-base font-semibold wrap-anywhere">{spool.name}</p>
        <p className="line-clamp-2 wrap-anywhere">
          {[spool.material, spool.vendor, spool.color_hex && "#" + spool.color_hex]
            .filter(Boolean)
            .join(" · ")}
        </p>
      </div>
    </div>
  );
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={text("label")}
      footer={<Button onClick={() => window.print()}>{uiText("Print")}</Button>}
    >
      <div className="grid justify-items-center gap-4">
        {label}
        <a className="text-sm underline" href={url.href}>
          {text("openRoll")}
        </a>
        <p className="text-sm text-muted-foreground wrap-anywhere">
          {text("scan", { host: url.host })}
        </p>
      </div>
      {open &&
        createPortal(
          <div aria-hidden className="spool-print-sheet">
            {label}
          </div>,
          document.body,
        )}
    </Modal>
  );
}
