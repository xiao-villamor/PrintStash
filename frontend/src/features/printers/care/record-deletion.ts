import { useState } from "react";

import { useMaintenanceMutation } from "@/features/printers/queries";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";

export interface RecordTarget {
  kind: "delete-window" | "delete-log";
  printerId: number;
  id: number;
}

export function useRecordDeletion() {
  const mutation = useMaintenanceMutation();
  const [target, setTarget] = useState<{ record: RecordTarget; session: number } | null>(null);
  async function confirm() {
    if (target === null || target.session !== getSessionVersion()) return;
    try {
      await mutation.mutateAsync(target.record);
      if (target.session === getSessionVersion()) setTarget(null);
    } catch (error) {
      if (target.session === getSessionVersion()) toast.error(error);
    }
  }
  return {
    asking: target !== null,
    pending: mutation.isPending,
    ask: (record: RecordTarget) => setTarget({ record, session: getSessionVersion() }),
    dismiss: () => {
      if (!mutation.isPending) setTarget(null);
    },
    confirm,
  };
}
