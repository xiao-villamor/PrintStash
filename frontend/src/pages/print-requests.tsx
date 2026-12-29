import { useState } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { ChevronRight, MessageSquareText } from "lucide-react";

import { PreparePrintRequest } from "@/components/print-requests/prepare-print-request";
import { PrintRequestDetail } from "@/components/print-requests/request-detail";
import { PrintRequestChip } from "@/components/print-requests/status-chip";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { PageContainer } from "@/components/ui/page-container";
import { PageHeader } from "@/components/ui/page-header";
import { Skeleton } from "@/components/ui/skeleton";
import { userMessage } from "@/lib/errors";
import { timeAgo } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { useRouter, useSearchParams } from "@/lib/navigation";
import { PRINT_REQUEST_STATUSES, printRequestStatusLabel } from "@/lib/print-request-status";
import { printRequestsOptions } from "@/lib/queries/print-requests";
import type { PrintRequestRead } from "@/types/sharing";

function useRequestsAddress() {
  const params = useSearchParams();
  const router = useRouter();
  const requested = params.get("request");
  function set(name: string, value: string | null) {
    const next = new URLSearchParams(params);
    if (value === null) next.delete(name);
    else next.set(name, value);
    router.replace(next.size ? `/requests?${next}` : "/requests");
  }
  return {
    status: PRINT_REQUEST_STATUSES.find((status) => status === params.get("status")) ?? null,
    request: requested !== null && /^[1-9]\d*$/.test(requested) ? Number(requested) : null,
    filter: (status: string) => set("status", status || null),
    open: (id: number) => set("request", String(id)),
    close: () => set("request", null),
  };
}

export default function PrintRequestsPage() {
  useUiLocale();
  const address = useRequestsAddress();
  const [preparing, setPreparing] = useState<PrintRequestRead | null>(null);
  const requests = useInfiniteQuery(printRequestsOptions(address.status));
  const items = requests.data?.pages.flatMap((page) => page.items);
  return (
    <PageContainer>
      <PageHeader
        title={uiText("requests.title")}
        description={uiText("requests.help")}
        actions={
          <select
            aria-label={uiText("Status")}
            value={address.status ?? ""}
            onChange={(event) => address.filter(event.target.value)}
            className="h-9 w-44 px-3 text-sm"
          >
            <option value="">{uiText("All")}</option>
            {PRINT_REQUEST_STATUSES.map((status) => (
              <option key={status} value={status}>
                {printRequestStatusLabel(status)}
              </option>
            ))}
          </select>
        }
      />
      <Card className="overflow-hidden" aria-busy={requests.isFetching || undefined}>
        {requests.isPending ? (
          <div role="status" aria-label={uiText("Loading…")} className="divide-y divide-border">
            {Array.from({ length: 6 }, (_, index) => (
              <div key={index} className="space-y-2 px-4 py-3">
                <Skeleton className="h-4 w-1/3" />
                <Skeleton className="h-3 w-1/4" />
              </div>
            ))}
          </div>
        ) : items && items.length > 0 ? (
          <ul className="divide-y divide-border">
            {items.map((request) => (
              <RequestRow key={request.id} request={request} onOpen={address.open} />
            ))}
          </ul>
        ) : items ? (
          <EmptyState
            icon={MessageSquareText}
            title={uiText(address.status ? "requests.emptyFilter" : "requests.empty")}
            description={address.status ? undefined : uiText("requests.emptyHelp")}
            action={
              address.status ? (
                <Button type="button" variant="outline" onClick={() => address.filter("")}>
                  {uiText("requests.showAll")}
                </Button>
              ) : undefined
            }
          />
        ) : null}
        {requests.error && (
          <ErrorState
            layout={items ? "inline" : "block"}
            className={items ? "m-4" : undefined}
            message={userMessage(requests.error)}
            retryLabel={uiText("Retry")}
            retrying={requests.isFetching}
            onRetry={() => void requests.refetch()}
          />
        )}
      </Card>
      {requests.hasNextPage && !requests.error && (
        <div className="flex justify-center">
          <Button
            type="button"
            variant="outline"
            loading={requests.isFetchingNextPage}
            onClick={() => void requests.fetchNextPage()}
          >
            {uiText("Load more")}
          </Button>
        </div>
      )}
      {address.request !== null && preparing === null && (
        <PrintRequestDetail
          key={address.request}
          id={address.request}
          onClose={address.close}
          onPrepare={setPreparing}
        />
      )}
      {preparing && <PreparePrintRequest request={preparing} onClose={() => setPreparing(null)} />}
    </PageContainer>
  );
}

function RequestRow({
  request,
  onOpen,
}: {
  request: PrintRequestRead;
  onOpen: (id: number) => void;
}) {
  const facts = [
    request.requester_name,
    uiText("requests.copies", { count: request.quantity }),
    request.material_wish,
  ].filter(Boolean);
  return (
    <li>
      <button
        type="button"
        onClick={() => onOpen(request.id)}
        className="flex w-full items-center gap-4 px-4 py-3 text-start hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
      >
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium">{request.model_name}</span>
          <span className="mt-0.5 block truncate text-field text-muted-foreground">
            {facts.join(" · ")}
          </span>
        </span>
        <PrintRequestChip status={request.status} />
        <time
          dateTime={request.created_at}
          className="w-24 shrink-0 text-end text-xs text-muted-foreground max-sm:hidden"
        >
          {timeAgo(request.created_at)}
        </time>
        <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      </button>
    </li>
  );
}
