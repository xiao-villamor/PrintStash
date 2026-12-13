import { ErrorState } from "@/components/ui/error-state";
import { ApiError } from "@/lib/errors";
import { formatNumber } from "@/lib/format";
import { reportText as t, type ReportMessage } from "./text";

const capacityMessages = {
  cost_report_source_limit: "sourceLimit",
  cost_report_detail_limit: "detailLimit",
  cost_report_reading_limit: "readingLimit",
  cost_report_export_bytes: "exportBytes",
} satisfies Record<string, ReportMessage>;

function limitFrom(error: ApiError) {
  try {
    const body: { capacity?: { limit?: number } } = JSON.parse(error.detail);
    const limit = body?.capacity?.limit;
    if (limit !== undefined && Number.isSafeInteger(limit) && limit > 0) return limit;
  } catch {
    // A reverse proxy can respond without a capacity envelope.
  }
  return null;
}

function errorMessage(error: Error, fallback: ReportMessage) {
  if (error instanceof ApiError) {
    if (error.status === 413) {
      const limit = limitFrom(error);
      const capacity = Object.entries(capacityMessages).find(([code]) => code === error.code);
      if (limit !== null && capacity) {
        return t(capacity[1], { limit: formatNumber(limit) });
      }
      return t("capacityLimit");
    }
    if (error.code === "cost_report_future_cut") return t("futureCut");
    if (error.status === 422) return t("invalidFilters");
    if (error.status === 404) return t("missingRevision");
  }
  return t(fallback);
}

export function ReportError({
  error,
  fallback,
  retry,
}: {
  error: Error;
  fallback: ReportMessage;
  retry?: () => void;
}) {
  const needsFilters = error instanceof ApiError && (error.status === 413 || error.status === 422);
  return (
    <ErrorState
      message={errorMessage(error, fallback)}
      onRetry={needsFilters ? undefined : retry}
      retryLabel={t("retry")}
    />
  );
}

export function Loading() {
  return (
    <p role="status" className="text-sm text-muted-foreground">
      {t("loading")}
    </p>
  );
}
