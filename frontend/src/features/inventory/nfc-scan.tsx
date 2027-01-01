import { Button } from "@/components/ui/button";
import { useInventoryText } from "./text";
import { useNfcScan } from "./use-nfc-scan";
import { serialReader } from "./nfc";
export function NfcScan() {
  const text = useInventoryText();
  const { reading, toggle } = useNfcScan();
  if (!serialReader()) return null;
  return (
    <Button type="button" size="sm" variant="outline" onClick={toggle}>
      {text(reading ? "cancelScan" : "scanNfc")}
    </Button>
  );
}
