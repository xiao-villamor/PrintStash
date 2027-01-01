import { useEffect, useRef, useState } from "react";

import { useRouter } from "@/lib/navigation";
import { toast } from "@/lib/toast";
import { scanRoll, serialReader } from "./nfc";
import { useTagLookup } from "./queries";
import { useInventoryText } from "./text";

export function useNfcScan(pair?: (uid: string) => void) {
  const lookup = useTagLookup();
  const active = useRef<AbortController | null>(null);
  const [reading, setReading] = useState(false);
  const router = useRouter();
  const text = useInventoryText();
  useEffect(() => () => active.current?.abort(), []);

  async function toggle() {
    const serial = serialReader();
    if (!serial) return;
    if (active.current) {
      active.current.abort();
      return;
    }
    const controller = new AbortController();
    active.current = controller;
    setReading(true);
    try {
      const port = await serial.requestPort();
      const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30000)]);
      const scan = await scanRoll(port, signal);
      if (controller.signal.aborted) return;
      if (pair) {
        if (scan.kind === "tag") pair(scan.uid);
        else toast.error(text("tagLabel"));
        return;
      }
      const ref = scan.kind === "label" ? scan.ref : await lookup(scan.uid);
      if (controller.signal.aborted) return;
      if (ref) router.push(`/materials?roll=${ref}`);
      else toast.error(text("tagUnknown"));
    } catch (error) {
      if (
        !controller.signal.aborted &&
        !(error instanceof DOMException && error.name === "NotFoundError")
      ) {
        toast.error(text("scanFailed"));
      }
    } finally {
      active.current = null;
      setReading(false);
    }
  }
  return { reading, toggle };
}
