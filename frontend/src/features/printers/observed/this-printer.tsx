import { Copy } from "lucide-react";

import { Button } from "@/components/ui/button";
import { formatNumber } from "@/lib/format";
import { providerAddress, providerSerial } from "@/lib/printer-providers";
import type { PrinterRead, PrinterSnapshot } from "@/types";
import { copyValue } from "./copy-value";
import { useObservedText, type ObservedText } from "./text";

function wifiStrength(dbm: number) {
  if (dbm >= -60) return "wifi.strong";
  return dbm >= -72 ? "wifi.fair" : "wifi.weak";
}

function Fact({ label, value, copy }: { label: string; value: string; copy?: ObservedText }) {
  return (
    <div className="items-center">
      <dt className="shrink-0">{label}</dt>
      <dd className="flex items-center justify-end gap-1">
        <span className={`min-w-0 ${copy ? "font-mono" : ""}`}>{value}</span>
        {copy && (
          <Button
            size="xs"
            variant="ghost"
            aria-label={copy("device.copy", { label })}
            onClick={() => void copyValue(value)}
          >
            <Copy className="size-4" aria-hidden="true" />
          </Button>
        )}
      </dd>
    </div>
  );
}

export function PrinterAddress({ printer }: { printer: PrinterRead }) {
  const t = useObservedText();
  if (!t) return null;
  const address = providerAddress(printer);
  return (
    <span className="flex items-center gap-1">
      <span className="min-w-0 wrap-anywhere">{address.replace(/^https?:\/\//, "")}</span>
      <Button
        size="icon-sm"
        className="size-6"
        variant="ghost"
        aria-label={t("device.copy", { label: t("device.address") })}
        onClick={() => void copyValue(address)}
      >
        <Copy className="size-4" aria-hidden="true" />
      </Button>
    </span>
  );
}

/** What someone needs at hand about this machine when it misbehaves or is set up again. */
export function ThisPrinter({
  printer,
  snapshot,
}: {
  printer: PrinterRead;
  snapshot: PrinterSnapshot;
}) {
  const t = useObservedText();
  if (!t) return null;
  const { firmware, wifi_dbm, developer_mode } = snapshot.device ?? {};
  const serial = providerSerial(printer);
  const unknown = t("device.unknown");
  const bambu = printer.provider === "bambu_lan";
  if (!bambu && !printer.access.can_admin) return null;
  return (
    <section className="printer-desk-section" aria-label={t("device.title")}>
      <div className="printer-desk-heading">
        <h2>{t("device.title")}</h2>
      </div>
      <dl className="printer-machine-facts">
        {bambu && (
          <>
            <Fact label={t("device.firmware")} value={firmware ?? unknown} />
            <Fact
              label={t("device.wifi")}
              value={
                wifi_dbm == null
                  ? unknown
                  : `${t(wifiStrength(wifi_dbm))} · ${formatNumber(wifi_dbm)} dBm`
              }
            />
            <Fact
              label={t("check.developer_mode")}
              value={developer_mode ? t(`device.${developer_mode}`) : unknown}
            />
          </>
        )}
        {printer.access.can_admin && (
          <>
            {serial && <Fact label={t("device.serial")} value={serial} copy={t} />}
            <Fact label={t("device.address")} value={providerAddress(printer)} copy={t} />
          </>
        )}
      </dl>
    </section>
  );
}
