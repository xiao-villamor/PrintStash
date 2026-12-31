import { useLayoutEffect, useRef, useState } from "react";

import { ElsewhereConfirmation } from "@/components/failed-destination";
import type { LastFailure } from "@/components/use-failed-destination";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type { PrinterRead } from "@/types";

/**
 * Asks before a file that failed on one printer goes to another. No destination means that
 * the queue chooses. The failure is read again before anything is sent. The question belongs
 * to one draft and closes when that draft changes.
 */
export function useElsewhereReview<Draft extends string | symbol>(
  lastFailure: LastFailure,
  chosen: readonly (PrinterRead | undefined)[],
  draft: Draft | null,
  send: () => void,
) {
  const { failed } = lastFailure;
  const [asked, setAsked] = useState<Draft | null>(null);
  const checking = useRef(false);
  const latest = useRef<{ draft: Draft | null; send: () => void }>({ draft: null, send });
  useLayoutEffect(() => {
    latest.current = { draft, send };
    return () => {
      latest.current = { draft: null, send };
    };
  });
  const destinations = chosen.filter((printer) => printer !== undefined);
  const elsewhere =
    failed !== null &&
    (destinations.length === 0 ||
      destinations.some((printer) => printer.id !== failed.printer?.id));

  async function whileItStands(next: () => void) {
    if (draft === null || checking.current) return;
    checking.current = true;
    try {
      const answer = await lastFailure.stillStands();
      if (latest.current.draft !== draft) return;
      if (answer === "yes") next();
      else if (answer === "changed") toast.error(uiText("queue.failureChanged"));
    } finally {
      checking.current = false;
    }
  }

  const sendLatest = () => latest.current.send();
  return {
    recheck: (next: () => void) => void whileItStands(next),
    ask: () => void whileItStands(elsewhere ? () => setAsked(draft) : sendLatest),
    dialog: (
      <ElsewhereConfirmation
        open={asked !== null && asked === draft}
        failed={failed}
        destinations={destinations.map((printer) => printer.name)}
        onClose={() => setAsked(null)}
        onConfirm={() => {
          setAsked(null);
          void whileItStands(sendLatest);
        }}
      />
    ),
  };
}
