import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { uiText } from "@/lib/locale";
import { shipmentError, shipmentText as text } from "./presentation";

export function ReadState({
  pending,
  error,
  retry,
  children,
}: {
  pending: boolean;
  error: Error | null;
  retry: () => void;
  children: ReactNode;
}) {
  if (pending)
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {uiText("Loading...")}
      </p>
    );
  if (error)
    return (
      <ErrorState
        message={shipmentError(error, true)}
        retryLabel={uiText("Retry")}
        onRetry={retry}
      />
    );
  return children;
}

export function MorePages({
  query,
}: {
  query: {
    hasNextPage: boolean;
    isFetching: boolean;
    isFetchNextPageError: boolean;
    error: Error | null;
    fetchNextPage: () => Promise<object>;
  };
}) {
  if (query.isFetchNextPageError)
    return (
      <ErrorState
        message={shipmentError(query.error, true)}
        retryLabel={uiText("Retry")}
        onRetry={() => void query.fetchNextPage()}
      />
    );
  if (!query.hasNextPage) return null;
  return (
    <Button
      type="button"
      className="justify-self-start"
      variant="outline"
      size="sm"
      loading={query.isFetching}
      onClick={() => void query.fetchNextPage()}
    >
      {text("more")}
    </Button>
  );
}
