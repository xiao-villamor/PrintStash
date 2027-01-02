import { toast } from "@/lib/toast";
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
  pending,
  discarded,
  onChange,
}: {
  uid: string | null;
  pending?: string;
  discarded: boolean;
  onChange: (uid: string | null | undefined) => void;
}) {
  const text = useInventoryText();
  const { reading, toggle } = useNfcScan((scanned) => {
    if (pending && scanned !== pending) {
      toast.error(text("tagMismatch"));
      return;
    }
    onChange(scanned);
  });
  const reader = serialReader();
  if (!uid && !reader && !pending) return null;
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm">
      {(uid || pending) && <span className="font-mono">{uid ?? pending}</span>}
      {pending && discarded ? (
        <>
          <span>{text("tagDiscarded")}</span>
          <Button type="button" size="sm" variant="outline" onClick={() => onChange(undefined)}>
            {text("undoDiscard")}
          </Button>
        </>
      ) : uid ? (
        <>
          {pending && <span>{text("tagMatched")}</span>}
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={() => onChange(pending ? undefined : null)}
          >
            {text("unlinkTag")}
          </Button>
        </>
      ) : (
        <>
          {reader && (
            <Button type="button" size="sm" variant="outline" onClick={toggle}>
              {text(reading ? "cancelScan" : pending ? "verifyTag" : "pairTag")}
            </Button>
          )}
          {pending && (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={reading}
              onClick={() => onChange(null)}
            >
              {text("discardTag")}
            </Button>
          )}
        </>
      )}
    </div>
  );
}
