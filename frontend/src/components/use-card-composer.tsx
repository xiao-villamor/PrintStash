import { useState } from "react";
import { isCancelledError, useQuery, useQueryClient } from "@tanstack/react-query";
import { CardSendTo, type PrintTarget } from "@/components/card-send-to";
import { cardRevisions } from "@/features/library/card-detail";
import { modelDetailOptions } from "@/features/library/model-detail";
import { toast } from "@/lib/toast";
import type { ModelRead } from "@/types";

function holds(detail: ModelRead | undefined, fileId: number): boolean {
  return detail?.files.some((file) => file.id === fileId) ?? false;
}

/**
 * The print composer behind a card's Print action. The Model's Revisions are
 * read when it is asked for. A view whose cards come and go keeps the hook above
 * them, so a composer in use outlives the card that opened it.
 */
export function useCardComposer() {
  const client = useQueryClient();
  const [target, setTarget] = useState<PrintTarget | null>(null);
  const detail = useQuery(modelDetailOptions(target?.model.id ?? null));
  const ready =
    target !== null &&
    detail.data !== undefined &&
    (holds(detail.data, target.fileId) || !detail.isFetching);
  const revisions = ready ? cardRevisions(detail.data) : null;
  return {
    target,
    preparing: target !== null && revisions === null && !detail.isError,
    prepare: async (next: PrintTarget) => {
      setTarget(next);
      const options = modelDetailOptions(next.model.id);
      const current = holds(client.getQueryData(options.queryKey), next.fileId);
      try {
        await client.fetchQuery(current ? options : { ...options, staleTime: 0 });
      } catch (error) {
        if (isCancelledError(error)) return;
        setTarget(null);
        toast.error(error);
      }
    },
    dialog: target && revisions && (
      <CardSendTo target={target} revisions={revisions} onClose={() => setTarget(null)} />
    ),
  };
}
