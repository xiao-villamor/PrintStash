import { StackedCopyField } from "@/components/settings/copy-field";
import { Button } from "@/components/ui/button";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { slicerAddress } from "@/lib/slicer-address";
import { PrinterSettingsSection } from "./printer-settings-layout";

/** The address that lets a slicer queue its G-code for this printer. */
export function PrinterSlicerSection({ printerId }: { printerId: number }) {
  return (
    <PrinterSettingsSection
      compact={false}
      id="slicer"
      title={uiText("slicer.title")}
      description={uiText("slicer.printerDescription")}
      action={
        <Button asChild size="xs" variant="outline">
          <Link href={`/settings?section=api&printer=${printerId}`}>
            {uiText("slicer.createKey")}
          </Link>
        </Button>
      }
    >
      <StackedCopyField
        label={uiText("Address")}
        detail={uiText("slicer.addressHint")}
        value={slicerAddress(printerId)}
        copyLabel={uiText("slicer.copyAddress")}
        failed={uiText("slicer.copyFailed")}
      />
    </PrinterSettingsSection>
  );
}
