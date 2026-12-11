/** Whether and how often printer telemetry is sampled; shared by setup and Settings. */
import { queryOptions, useMutation, useQueryClient } from "@tanstack/react-query";
import { getTelemetrySampling, saveTelemetrySampling } from "@/lib/api/analytics";

const samplingKey = ["analytics", "telemetry-sampling"] as const;

export function telemetrySamplingOptions() {
  return queryOptions({
    queryKey: samplingKey,
    queryFn: ({ signal }) => getTelemetrySampling(signal),
    retry: false,
  });
}

/** Saves a choice and replaces the cached snapshot with the server's answer. */
export function useSaveTelemetrySampling() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: saveTelemetrySampling,
    onSuccess: (updated) => client.setQueryData(samplingKey, updated),
  });
}
