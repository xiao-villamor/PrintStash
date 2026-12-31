import type { UseQueryResult } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { Held } from "@/components/statistics/held";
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
 * waits for print analytics; otherwise what `children` draws from the data. A
 * new range keeps the last reading until the new one, and every read named in
 * `alongside`, can replace it whole.
 */
export function PanelStatus<Data extends { rows: unknown[] }>({
  query,
  alongside = [],
  identity = "",
  height,
  children,
}: {
  query: UseQueryResult<Data | TelemetryUnavailable>;
  alongside?: readonly UseQueryResult<unknown>[];
  identity?: string;
  height: number;
  children: (data: Data) => ReactNode;
}) {
  return (
    <Held
      key={identity}
      waiting={query.isPending || alongside.some((read) => read.isLoading)}
      placeholder={<Skeleton className="w-full" style={{ height }} />}
      className="flex min-h-0 flex-1 flex-col"
    >
      {() => {
        if (query.isPending) return null;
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
      }}
    </Held>
  );
}

export function PanelEmpty({ text = uiText("No data for this period") }: { text?: string }) {
  return <Note>{text}</Note>;
}
