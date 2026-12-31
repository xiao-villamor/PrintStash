import { skipToken, useQuery } from "@tanstack/react-query";
import { getQueueAdvice } from "@/lib/api/fleet";
import type { InsightKind } from "@/lib/api/insights";
import type { MessageKey } from "@/lib/locale";

export const insightKeys = ["print-insights"] as const;

export const insightTitles = {
  duration_drift: "Estimated duration drift",
  segment_failure: "Elevated failure rate in a segment",
  temperature_failure: "Temperature associated with failed prints",
  thermal_instability: "Thermal instability before a print ends",
  filament_drift: "Measured filament differs from the estimate",
  maintenance_drift: "More failures after 300 printing hours since maintenance",
  printer_degradation: "This printer is failing more often",
  printer_failure: "This printer fails more often than the rest of the fleet",
  model_failure: "Repeated failures for this model",
  filament_waste: "More prints are wasting filament",
  cost_drift: "Actual print cost differs from the estimate more often",
  fleet_imbalance: "Idle printer with jobs waiting",
  spool_shortage: "Assigned spool may run out",
} satisfies Record<InsightKind, MessageKey>;

type QueueChoice = Parameters<typeof getQueueAdvice>[0];

export function useQueueAdvice(choice: QueueChoice | null) {
  return useQuery({
    queryKey: ["queue-advice", choice],
    queryFn: choice ? ({ signal }) => getQueueAdvice(choice, signal) : skipToken,
    retry: false,
    staleTime: 30_000,
  }).data;
}
