import { useId, useState, type ReactNode } from "react";
import { insightKeys } from "@/lib/queries/insights";
import { useMutation, useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { setInsightFeedback, type InsightFeedback } from "@/lib/api/insights";
import { userMessage } from "@/lib/errors";
import { currentLocale, uiText } from "@/lib/locale";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";

export function InsightDisclosure({ label, children }: { label: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  return (
    <div>
      <Button
        type="button"
        variant="ghost"
        size="sm"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen((expanded) => !expanded)}
      >
        {label}
      </Button>
      <div id={panelId} hidden={!open}>
        {open && children}
      </div>
    </div>
  );
}

export function RateEvidence({
  label,
  rate,
}: {
  label: string;
  rate: { value: number; numerator: number; denominator: number; ci95: [number, number] };
}) {
  const format = new Intl.NumberFormat(currentLocale(), {
    style: "percent",
    maximumFractionDigits: 1,
  });
  return (
    <div>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="tabular-nums">
        {format.format(rate.value)} ({rate.numerator}/{rate.denominator})
      </dd>
      <dd className="text-xs text-muted-foreground tabular-nums">
        {uiText("95% CI")} {format.format(rate.ci95[0])}–{format.format(rate.ci95[1])}
      </dd>
    </div>
  );
}

export function InsightFeedbackControls({
  finding,
}: {
  finding: { id: number; opened_at: string; helpful: boolean | null };
}) {
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async ({
      feedback,
      authority,
    }: {
      feedback: InsightFeedback;
      authority: number;
    }) => {
      requireSessionVersion(authority);
      await setInsightFeedback(finding.id, feedback);
      requireSessionVersion(authority);
    },
    onSuccess: () => client.invalidateQueries({ queryKey: insightKeys }),
  });
  const submit = (feedback: InsightFeedback) =>
    mutation.mutate({ feedback, authority: getSessionVersion() });
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-2">
        <Button
          size="xs"
          variant="outline"
          disabled={mutation.isPending}
          onClick={() => submit({ opened_at: finding.opened_at, action: "snooze", days: 7 })}
        >
          {uiText("Snooze for 7 days")}
        </Button>
        <Button
          size="xs"
          variant="ghost"
          disabled={mutation.isPending}
          onClick={() => submit({ opened_at: finding.opened_at, action: "dismiss" })}
        >
          {uiText("Dismiss")}
        </Button>
        {[true, false].map((helpful) => (
          <Button
            key={String(helpful)}
            size="xs"
            variant="ghost"
            aria-pressed={finding.helpful === helpful}
            className="aria-pressed:bg-accent aria-pressed:text-accent-foreground"
            disabled={mutation.isPending}
            onClick={() => submit({ opened_at: finding.opened_at, action: "rate", helpful })}
          >
            {uiText(helpful ? "Helpful" : "Not helpful")}
          </Button>
        ))}
      </div>
      {mutation.isError && (
        <p role="alert" className="text-sm text-destructive">
          {userMessage(mutation.error)}
        </p>
      )}
    </div>
  );
}
