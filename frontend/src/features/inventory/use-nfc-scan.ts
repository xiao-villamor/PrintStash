import { useEffect, useRef, useState } from "react";

import { useRouter } from "@/lib/navigation";
import { toast } from "@/lib/toast";
import { scanRoll, serialReader } from "./nfc";
import { useInventoryText } from "./text";

export function useNfcScan() {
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
      const ref = await scanRoll(port, signal);
      if (!controller.signal.aborted) router.push(`/materials?roll=${ref}`);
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
