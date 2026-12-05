import { insightKeys } from "@/lib/queries/insights";
import { useEffect, useId, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { CatalogInsightCard } from "@/components/catalog-insight-card";
import { InsightNotificationSettings } from "@/components/insight-notification-settings";
import { InsightFeedbackControls, RateEvidence } from "@/components/insight-controls";
import { AnalyticsSparkline } from "@/components/analytics-sparkline";
import { dailyAnalyticsValues } from "@/lib/analytics-values";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { ErrorState } from "@/components/ui/error-state";
import { getBusinessSeries } from "@/lib/api/analytics";
import {
  confirmDurationCorrection,
  getDurationInsights,
  getCatalogInsights,
  type DurationInsight,
} from "@/lib/api/insights";
import { useAuth } from "@/lib/auth-context";
import { followAnalytics } from "@/lib/events";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { currentLocale, uiText } from "@/lib/locale";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";

function DurationEvidence({
  finding,
  spoolFilamentId,
}: {
  finding: DurationInsight;
  spoolFilamentId: number;
}) {
  const query = useQuery({
    queryKey: [
      "insight-series",
      finding.printer_id,
      spoolFilamentId,
      finding.slicer_name,
      finding.observed_from,
      finding.observed_through,
    ],
    queryFn: ({ signal }) =>
      getBusinessSeries(
        "duration_accuracy",
        {
          step: "day",
          timezone: "UTC",
          weekStart: 0,
          from: finding.observed_from,
          to: finding.observed_through,
          printer: String(finding.printer_id),
          spoolFilamentId,
          slicer: finding.slicer_name,
        },
        signal,
      ),
    staleTime: 30_000,
  });
  const rows = query.data && "rows" in query.data ? query.data.rows : null;
  if (!rows || rows.length === 0) {
    return (
      <p className="text-xs text-muted-foreground">
        {uiText(query.isPending ? "Loading evidence…" : "No series is available.")}
      </p>
    );
  }
  const values = dailyAnalyticsValues(
    finding.observed_from,
    finding.observed_through,
    rows.map(({ keys, values }) => {
      const median = values.p50;
      return [keys.bucket, median && "value" in median ? median.value : null];
    }),
  );
  return <AnalyticsSparkline values={values} label={uiText("Median duration factor by day")} />;
}

function DurationCard({ finding }: { finding: DurationInsight }) {
  const [confirmation, setConfirmation] = useState<{
    observedThrough: string;
    factor: string;
    authority: number;
  } | null>(null);
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async ({
      observedThrough,
      authority,
    }: {
      observedThrough: string;
      authority: number;
    }) => {
      requireSessionVersion(authority);
      await confirmDurationCorrection(finding.id, observedThrough);
      requireSessionVersion(authority);
    },
    onSuccess: async () => {
      setConfirmation(null);
      await Promise.all([
        client.invalidateQueries({ queryKey: insightKeys }),
        client.invalidateQueries({ queryKey: ["queue-advice"] }),
      ]);
    },
  });
  const factor = new Intl.NumberFormat(currentLocale(), { maximumFractionDigits: 2 }).format(
    finding.duration_factor,
  );
  const applied = finding.applied_factor === finding.duration_factor;
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          {uiText(
            finding.direction === "slower"
              ? "Prints take longer than estimated"
              : "Prints finish sooner than estimated",
          )}
        </CardTitle>
        <p className="text-sm text-muted-foreground">
          {finding.printer_name} · {finding.filament_profile_name} · {finding.slicer_name}
        </p>
      </CardHeader>
      <CardContent className="space-y-4">
        <p className="text-sm">
          {uiText("Median duration: {value1}× the slicer estimate", { value1: factor })}
        </p>
        <dl className="grid grid-cols-2 gap-3 text-sm">
          <RateEvidence label={uiText("This printer")} rate={finding.cohort} />
          <RateEvidence label={uiText("Comparable printers")} rate={finding.reference} />
        </dl>
        {finding.spool_filament_id !== null && (
          <details onToggle={(event) => setEvidenceOpen(event.currentTarget.open)}>
            <summary className="cursor-action text-sm font-medium">
              {uiText("Duration evidence")}
            </summary>
            {evidenceOpen && (
              <DurationEvidence finding={finding} spoolFilamentId={finding.spool_filament_id} />
            )}
          </details>
        )}
        <div className="flex flex-wrap gap-2">
          <Button
            size="xs"
            disabled={applied || mutation.isPending || finding.duration_factor <= 0}
            onClick={() => {
              mutation.reset();
              setConfirmation({
                observedThrough: finding.observed_through,
                factor,
                authority: getSessionVersion(),
              });
            }}
          >
            {uiText(applied ? "Correction applied" : "Apply estimate correction")}
          </Button>
        </div>
        <InsightFeedbackControls finding={finding} />
        <ConfirmModal
          open={confirmation !== null}
          onClose={() => setConfirmation(null)}
          onConfirm={() =>
            confirmation &&
            mutation.mutate({
              observedThrough: confirmation.observedThrough,
              authority: confirmation.authority,
            })
          }
          busy={mutation.isPending}
          variant="default"
          title={uiText("Apply estimate correction")}
          description={uiText("Multiply matching queue estimates by {value1} on this printer.", {
            value1: confirmation?.factor ?? factor,
          })}
          confirmLabel={uiText("Apply correction")}
        >
          {mutation.isError && (
            <p role="alert" className="text-sm text-destructive">
              {userMessage(mutation.error)}
            </p>
          )}
        </ConfirmModal>
      </CardContent>
    </Card>
  );
}

export function PrintInsights({
  printerId,
  profileId,
  modelId,
  standalone = false,
}: {
  printerId?: number;
  profileId?: number;
  modelId?: number;
  standalone?: boolean;
}) {
  useUiLocale();
  const heading = useId();
  const { user } = useAuth();
  const durationEnabled = user?.is_superuser === true && modelId === undefined;
  const catalogEnabled = Boolean(user) && profileId === undefined;
  const duration = useQuery({
    queryKey: [...insightKeys, "duration", user?.id, printerId, profileId],
    queryFn: ({ signal }) => getDurationInsights({ printerId, profileId }, signal),
    enabled: durationEnabled,
    staleTime: 30_000,
    retry: false,
  });
  const catalog = useQuery({
    queryKey: [...insightKeys, "catalog", user?.id, printerId, modelId],
    queryFn: ({ signal }) => getCatalogInsights({ printerId, modelId }, signal),
    enabled: catalogEnabled,
    staleTime: 30_000,
    retry: false,
  });
  const client = useQueryClient();
  useEffect(() => {
    if (!durationEnabled && !catalogEnabled) return;
    return followAnalytics(() => void client.invalidateQueries({ queryKey: insightKeys }));
  }, [client, durationEnabled, catalogEnabled]);
  const hasFindings = Boolean(duration.data?.length || catalog.data?.length);
  const pending = (durationEnabled && duration.isPending) || (catalogEnabled && catalog.isPending);
  const failed = duration.isError || catalog.isError;
  if (!user || (!standalone && !hasFindings)) return null;
  return (
    <section aria-labelledby={heading} className="space-y-3">
      <h2 id={heading} className="text-base font-semibold">
        {uiText("Print insights")}
      </h2>
      {standalone && user.is_superuser && <InsightNotificationSettings userId={user.id} />}
      {pending && (
        <p role="status" className="text-sm text-muted-foreground">
          {uiText("Loading insights…")}
        </p>
      )}
      {failed && (
        <ErrorState
          message={uiText("Could not load insights.")}
          retryLabel={uiText("Retry")}
          onRetry={() => {
            if (durationEnabled) void duration.refetch();
            if (catalogEnabled) void catalog.refetch();
          }}
        />
      )}
      {!pending && !failed && !hasFindings && (
        <p className="text-sm text-muted-foreground">{uiText("No active insights.")}</p>
      )}
      <div className="grid gap-3 xl:grid-cols-2">
        {duration.data?.map((finding) => (
          <DurationCard key={`${finding.id}:${finding.opened_at}`} finding={finding} />
        ))}
        {catalog.data?.map((finding) => (
          <CatalogInsightCard key={`${finding.id}:${finding.opened_at}`} finding={finding} />
        ))}
      </div>
    </section>
  );
}
