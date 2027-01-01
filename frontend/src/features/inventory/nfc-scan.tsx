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

export function NfcBinding({
  uid,
  onChange,
}: {
  uid: string | null;
  onChange: (uid: string | null) => void;
}) {
  const text = useInventoryText();
  const { reading, toggle } = useNfcScan(onChange);
  if (!uid && !serialReader()) return null;
  return (
    <div className="flex items-center gap-3">
      {uid && <span className="font-mono text-sm">{uid}</span>}
      <Button
        type="button"
        size="sm"
        variant="outline"
        onClick={uid ? () => onChange(null) : toggle}
      >
        {text(uid ? "unlinkTag" : reading ? "cancelScan" : "pairTag")}
      </Button>
    </div>
  );
}
