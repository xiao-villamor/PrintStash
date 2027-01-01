import { useEffect } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { subscribeEvents } from "@/lib/events";
import { historyKey, running, statusKey, statusOptions } from "./queries";

export function useStatus(modelId: number, id: string | null) {
  const client = useQueryClient();
  const status = useQuery(statusOptions(id));
  const jobId = status.data?.job_id;
  const active = running(status.data);
  useEffect(() => {
    return subscribeEvents((notice) => {
      const resync = notice.type === "resync";
      const changed = notice.type === "job" && notice.kind === "slicing.slice";
      if (resync || changed) void client.invalidateQueries({ queryKey: historyKey(modelId) });
      if (id && (resync || (changed && active && (!jobId || jobId === notice.job_id))))
        void client.invalidateQueries({ queryKey: statusKey(id) });
    });
  }, [modelId, id, active, client, jobId]);
  return status;
}
