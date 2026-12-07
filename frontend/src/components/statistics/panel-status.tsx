import type { UseQueryResult } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { ErrorState } from "@/components/ui/error-state";
import { Skeleton } from "@/components/ui/skeleton";
import type { TelemetryUnavailable } from "@/lib/api/analytics";
import { ApiError } from "@/lib/errors";
import { uiText } from "@/lib/locale";

function Note({ children }: { children: ReactNode }) {
  return <p className="py-6 text-sm text-muted-foreground">{children}</p>;
}

/**
 * A panel's reading while it loads, fails, is reserved for administrators or
 * waits for print analytics; otherwise what `children` draws from the data.
 */
export function PanelStatus<Data extends { rows: unknown[] }>({
  query,
  height,
  children,
}: {
  query: UseQueryResult<Data | TelemetryUnavailable>;
  height: number;
  children: (data: Data) => ReactNode;
}) {
  if (query.isPending) return <Skeleton className="w-full" style={{ height }} />;
  if (query.error instanceof ApiError && query.error.status === 403)
    return <Note>{uiText("dashboards.adminOnly")}</Note>;
  if (query.isError)
    return (
      <ErrorState
        message={uiText("dashboards.panelFailed")}
        retryLabel={uiText("Retry")}
        onRetry={() => void query.refetch()}
      />
    );
  if ("status" in query.data) return <Note>{uiText("dashboards.unavailable")}</Note>;
  return children(query.data);
}

export function PanelEmpty() {
  return <Note>{uiText("No data for this period")}</Note>;
}
