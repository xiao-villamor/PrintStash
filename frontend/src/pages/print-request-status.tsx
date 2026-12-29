import { useEffect, useState } from "react";
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import { Check, X } from "lucide-react";

import { SharedLinkFailure, SharedLinkLoading } from "@/components/shared-collection/link-state";
import { formatCalendarDate } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { printRequestStatusLabel } from "@/lib/print-request-status";
import { publicPrintRequestOptions } from "@/lib/queries/sharing";
import { cn } from "@/lib/utils";
import type { PrintRequestStatus, PublicPrintRequestRead } from "@/types/sharing";

const STEPS = ["received", "accepted", "printing", "ready"] as const satisfies PrintRequestStatus[];

export default function PrintRequestStatusPage() {
  const { token = "" } = useParams({ strict: false });
  return <StatusScope key={token} token={token} />;
}

function StatusScope({ token }: { token: string }) {
  const [client] = useState(() => new QueryClient());
  useEffect(() => () => client.clear(), [client]);
  return (
    <QueryClientProvider client={client}>
      <StatusContent token={token} />
    </QueryClientProvider>
  );
}

function StatusContent({ token }: { token: string }) {
  const locale = useUiLocale();
  const request = useQuery(publicPrintRequestOptions(token));
  useEffect(() => {
    document.title = uiText("sharing.yourRequest");
  }, [locale]);
  if (request.isPending) return <SharedLinkLoading />;
  if (request.isError)
    return (
      <SharedLinkFailure
        error={request.error}
        retrying={request.isFetching}
        onRetry={() => void request.refetch()}
        title={uiText("sharing.requestUnavailable")}
        refusal={uiText("sharing.requestUnavailableHelp")}
      />
    );
  return <RequestStatus request={request.data} />;
}

function RequestStatus({ request }: { request: PublicPrintRequestRead }) {
  const facts = [
    { label: uiText("Quantity"), value: String(request.quantity) },
    { label: uiText("sharing.materialWish"), value: request.material_wish },
    { label: uiText("sharing.sentOn"), value: formatCalendarDate(request.created_at) },
  ].filter((fact) => fact.value !== null);
  return (
    <div className="min-h-screen bg-background px-4 py-10 text-foreground">
      <main className="mx-auto w-full max-w-xl rounded-lg border border-border bg-card p-6">
        <p className="text-xs text-muted-foreground">{uiText("sharing.yourRequest")}</p>
        <h1 className="mt-1 text-balance wrap-anywhere text-2xl font-semibold leading-tight tracking-tight">
          {request.model_name}
        </h1>
        <dl className="mt-4 grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-1.5 text-sm">
          {facts.map((fact) => (
            <div key={fact.label} className="contents">
              <dt className="text-muted-foreground">{fact.label}</dt>
              <dd className="wrap-anywhere">{fact.value}</dd>
            </div>
          ))}
        </dl>
        <div className="mt-6 border-t border-border pt-5" role="status">
          {request.status === "declined" ? (
            <Declined message={request.decline_message} />
          ) : (
            <Progress status={request.status} />
          )}
        </div>
        <p className="mt-6 text-xs text-muted-foreground">
          {uiText("sharing.statusRetention", { count: request.retention_days })}
        </p>
      </main>
    </div>
  );
}

function Declined({ message }: { message: string | null }) {
  return (
    <div className="flex items-start gap-3">
      <X className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />
      <div className="min-w-0">
        <p className="text-sm font-semibold">{printRequestStatusLabel("declined")}</p>
        {message && (
          <p className="mt-1 whitespace-pre-line wrap-anywhere text-sm text-muted-foreground">
            {message}
          </p>
        )}
      </div>
    </div>
  );
}

function Progress({ status }: { status: (typeof STEPS)[number] }) {
  const reached = STEPS.indexOf(status);
  return (
    <ol className="grid grid-cols-4 gap-2">
      {STEPS.map((step, index) => (
        <li
          key={step}
          aria-current={index === reached ? "step" : undefined}
          className={cn(
            "min-w-0 border-t-2 pt-2 text-sm",
            index <= reached ? "border-primary" : "border-border text-muted-foreground",
            index === reached && "font-semibold",
          )}
        >
          <span className="flex items-center gap-1.5 wrap-anywhere">
            {index < reached && <Check className="size-3.5 shrink-0" aria-hidden />}
            {printRequestStatusLabel(step)}
          </span>
        </li>
      ))}
    </ol>
  );
}
