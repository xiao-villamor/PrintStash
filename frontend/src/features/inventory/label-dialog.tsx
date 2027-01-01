import { useState, useId } from "react";
import { Checkbox } from "@/components/ui/checkbox";
import { Segmented } from "@/components/ui/segmented";
import { FilamentSpool } from "@/components/filament-spool";
import { gramsText } from "./balance";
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
  const id = useId();
  const [size, setSize] = useState<"standard" | "compact">("standard");
  const [copies, setCopies] = useState(1);
  const [fields, setFields] = useState({
    vendor: true,
    color: true,
    weight: false,
    location: false,
  });
  const options = [
    { key: "vendor", name: uiText("Manufacturer"), available: !!spool.vendor },
    { key: "color", name: uiText("Color"), available: !!spool.color_hex },
    { key: "weight", name: text("initial"), available: true },
    { key: "location", name: uiText("materials.storageLocation"), available: !!spool.location },
  ] as const;
  const url = new URL("/materials", window.location.origin);
  url.searchParams.set("roll", spool.label_ref);
  const label = (
    <div className="spool-label" data-size={size}>
      <QrCode value={url.href} label={text("label")} className="size-full" />
      <div className="min-w-0">
        <p className="flex items-center gap-1 font-medium">
          {fields.color && spool.color_hex && (
            <span aria-hidden>
              <FilamentSpool colorHex={spool.color_hex} className="size-4" />
            </span>
          )}
          {text("labelId", { id: String(spool.id) })}
        </p>
        <p className="spool-label-name line-clamp-2 font-semibold wrap-anywhere">{spool.name}</p>
        <p className="line-clamp-2 wrap-anywhere">
          {[
            spool.material,
            fields.weight && gramsText(spool.initial_g),
            fields.location && spool.location,
            fields.vendor && spool.vendor,
            fields.color && spool.color_hex && "#" + spool.color_hex,
          ]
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
        <div className="flex w-full flex-wrap items-center justify-between gap-3">
          <Segmented
            label={text("labelSize")}
            value={size}
            onChange={setSize}
            options={[
              { value: "standard", label: text("standardSize") },
              { value: "compact", label: text("compactSize") },
            ]}
          />
          <label htmlFor={id} className="flex items-center gap-2 text-sm">
            {text("copies")}
            <select
              className="h-9 rounded-md border border-field-edge bg-field-surface px-2"
              id={id}
              value={copies}
              onChange={(event) => setCopies(Number(event.target.value))}
            >
              {Array.from({ length: 12 }, (_, i) => (
                <option key={i + 1} value={i + 1}>
                  {i + 1}
                </option>
              ))}
            </select>
          </label>
        </div>
        {label}
        <div className="grid w-full grid-cols-2 gap-3">
          {options
            .filter((option) => option.available)
            .map(({ key, name }) => (
              <label key={key} className="flex items-center gap-2 text-sm">
                <Checkbox
                  ariaLabel={name}
                  checked={fields[key]}
                  onChange={(checked) => setFields((current) => ({ ...current, [key]: checked }))}
                />
                {name}
              </label>
            ))}
        </div>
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
            {Array.from({ length: copies }, (_, index) => (
              <div key={index}>{label}</div>
            ))}
          </div>,
          document.body,
        )}
    </Modal>
  );
}
