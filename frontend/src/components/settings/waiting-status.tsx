import { SettingsStatus } from "@/components/settings-card";
import { clockTime, useCountdown } from "@/lib/use-countdown";

/** Something this page waits for, and how long it stays open. */
export function WaitingStatus({ expiresAt, children }: { expiresAt: number; children: string }) {
  const seconds = useCountdown(expiresAt);
  return (
    <span className="inline-flex items-center gap-3">
      <span role="status" className="inline-flex">
        <SettingsStatus tone="waiting">{children}</SettingsStatus>
      </span>
      <span role="timer" className="font-mono text-field tabular-nums text-muted-foreground">
        {clockTime(seconds)}
      </span>
    </span>
  );
}
