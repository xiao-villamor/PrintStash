import { useQueryClient, type QueryClient } from "@tanstack/react-query";

import { printHistoryChanged } from "@/features/library/model-detail";
import { printerKeys } from "@/features/printers/queries";
import { reviewPrintJob } from "@/lib/api";
import { queryKeys } from "@/lib/query-client";
import { statisticsKeys } from "@/lib/queries/statistics";
import { withSessionRequest } from "@/lib/session-transport";
import type { PrintReviewWrite } from "@/types";

/** Refresh every view that shows how a print came out. */
export async function reviewChanged(client: QueryClient, modelId: number | null): Promise<void> {
  if (modelId === null)
    void client.invalidateQueries({
      queryKey: queryKeys.models,
      predicate: ({ queryKey }) => queryKey[2] === "print-jobs",
    });
  else printHistoryChanged(client, modelId);
  await Promise.all([
    client.invalidateQueries({
      queryKey: printerKeys.all,
      predicate: ({ queryKey }) => queryKey[2] === "jobs",
    }),
    client.invalidateQueries({ queryKey: statisticsKeys.all }),
  ]);
}

export function useReviewPrint(modelId: number | null) {
  const client = useQueryClient();
  return (jobId: number, answer: PrintReviewWrite | null) =>
    withSessionRequest(async (request) => {
      await reviewPrintJob(jobId, answer);
      request.assertCurrent();
      await reviewChanged(client, modelId);
    });
}
