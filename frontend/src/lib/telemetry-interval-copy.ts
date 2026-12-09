import type { TelemetryInterval } from "@/lib/api/analytics";

/** Message keys naming each sampling interval and its cost, for setup and Settings. */
export const telemetryIntervalCopy = {
  "5s": { label: "telemetrySampling.every5", hint: "telemetrySampling.hint5" },
  "15s": { label: "telemetrySampling.every15", hint: "telemetrySampling.hint15" },
  "30s": { label: "telemetrySampling.every30", hint: "telemetrySampling.hint30" },
  "60s": { label: "telemetrySampling.every60", hint: "telemetrySampling.hint60" },
} as const satisfies Record<TelemetryInterval, { label: string; hint: string }>;
