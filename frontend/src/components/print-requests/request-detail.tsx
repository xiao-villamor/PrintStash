import { useId, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Box } from "lucide-react";

import { PRINT_JOB_PRESENTATION } from "@/components/model-detail/presentation";
import { ProtectedThumbnail } from "@/components/protected-thumbnail";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { FormField } from "@/components/ui/form-field";
import { inputClasses } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { Skeleton } from "@/components/ui/skeleton";
import { cardRevisions } from "@/features/library/card-detail";
import { modelDetailOptions } from "@/features/library/model-detail";
import { userMessage } from "@/lib/errors";
import { formatCalendarDate } from "@/lib/format";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { usePrinters } from "@/lib/queries";
import { printRequestOptions, usePrintRequestDecisions } from "@/lib/queries/print-requests";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import type { PrintRequestRead } from "@/types/sharing";
import { PrintRequestChip } from "./status-chip";

export function PrintRequestDetail({
  id,
  onClose,
  onPrepare,
}: {
  id: number;
  onClose: () => void;
  onPrepare: (request: PrintRequestRead) => void;
}) {
  const query = useQuery(printRequestOptions(id));
  if (query.data)
    return <LoadedRequest request={query.data} onClose={onClose} onPrepare={onPrepare} />;
  return (
    <Modal open onClose={onClose} title={uiText("requests.one")}>
      {query.isPending ? (
        <div role="status" aria-label={uiText("Loading…")} className="space-y-3">
          <Skeleton className="h-4 w-1/2" />
          <Skeleton className="h-4 w-2/3" />
          <Skeleton className="h-4 w-1/3" />
        </div>
      ) : (
        <ErrorState
          message={userMessage(query.error)}
          retryLabel={uiText("Retry")}
          retrying={query.isFetching}
          onRetry={() => void query.refetch()}
        />
      )}
    </Modal>
  );
}

function LoadedRequest({
  request,
  onClose,
  onPrepare,
}: {
  request: PrintRequestRead;
  onClose: () => void;
  onPrepare: (request: PrintRequestRead) => void;
}) {
  const { accept, decline, ready } = usePrintRequestDecisions();
  const [declining, setDeclining] = useState(false);
  const model = useQuery(modelDetailOptions(request.model_id));
  const open = request.status !== "ready" && request.status !== "declined";
  const printers = usePrinters();
  const role = model.data?.effective_role;
  const canPrint =
    (role === "edit" || role === "admin") &&
    printers.data?.some((printer) => printer.access.can_print) === true;
  const sliced = cardRevisions(model.data).length > 0;
  const busy = accept.isPending || ready.isPending;

  async function doAccept() {
    try {
      const accepted = await accept.mutateAsync({ id: request.id });
      if (canPrint && sliced) onPrepare(accepted);
    } catch (error) {
      toast.error(error);
    }
  }

  if (declining)
    return (
      <DeclineRequest
        request={request}
        busy={decline.isPending}
        onBack={() => setDeclining(false)}
        onDecline={async (message) => {
          try {
            await decline.mutateAsync({ id: request.id, message });
            onClose();
          } catch (error) {
            toast.error(error);
          }
        }}
      />
    );

  return (
    <Modal
      open
      onClose={onClose}
      dismissible={!busy}
      title={request.model_name}
      headerExtra={<PrintRequestChip status={request.status} />}
      footer={
        open ? (
          <>
            <Button
              type="button"
              variant="danger"
              className="me-auto"
              disabled={busy}
              onClick={() => setDeclining(true)}
            >
              {uiText("requests.decline")}
            </Button>
            {request.status === "received" ? (
              <Button
                type="button"
                loading={accept.isPending}
                disabled={model.isLoading || printers.isLoading}
                onClick={() => void doAccept()}
              >
                {uiText("requests.accept")}
              </Button>
            ) : (
              <>
                {canPrint && sliced && (
                  <Button
                    type="button"
                    variant={request.jobs.length > 0 ? "outline" : "default"}
                    disabled={busy}
                    onClick={() => onPrepare(request)}
                  >
                    {uiText("modelDetail.preparePrint")}
                  </Button>
                )}
                <Button
                  type="button"
                  variant={canPrint && sliced && request.jobs.length === 0 ? "outline" : "default"}
                  loading={ready.isPending}
                  onClick={() =>
                    ready.mutate({ id: request.id }, { onError: (error) => toast.error(error) })
                  }
                >
                  {uiText("requests.markReady")}
                </Button>
              </>
            )}
          </>
        ) : undefined
      }
    >
      <div className="flex gap-5 max-sm:flex-col">
        <ProtectedThumbnail
          path={model.data?.thumbnail_url}
          alt=""
          className="grid size-32 shrink-0 place-items-center overflow-hidden rounded-lg border border-border bg-muted"
          imageClassName="size-full object-contain"
          placeholder={<Box className="size-6 text-muted-foreground" aria-hidden />}
        />
        <RequestFacts request={request} />
      </div>
      {request.model_id === null ? (
        <p className="mt-5 text-sm text-muted-foreground">{uiText("requests.modelGone")}</p>
      ) : (
        open &&
        canPrint &&
        model.isSuccess &&
        !sliced && (
          <p className="mt-5 text-sm text-muted-foreground">{uiText("requests.notSliced")}</p>
        )
      )}
    </Modal>
  );
}

function RequestFacts({ request }: { request: PrintRequestRead }) {
  return (
    <dl className="grid min-w-0 flex-1 grid-cols-[auto_minmax(0,1fr)] content-start gap-x-6 gap-y-2 text-sm">
      <Fact label={uiText("requests.from")}>{request.requester_name}</Fact>
      <Fact label={uiText("requests.contact")}>
        {request.contact ?? uiText("requests.notGiven")}
      </Fact>
      <Fact label={uiText("Quantity")}>{request.quantity}</Fact>
      {request.material_wish && (
        <Fact label={uiText("sharing.materialWish")}>{request.material_wish}</Fact>
      )}
      {request.message && (
        <Fact label={uiText("sharing.message")}>
          <span className="whitespace-pre-line">{request.message}</span>
        </Fact>
      )}
      <Fact label={uiText("requests.collection")}>{request.collection_name}</Fact>
      <Fact label={uiText("requests.received")}>{formatCalendarDate(request.created_at)}</Fact>
      {request.model_id !== null && (
        <Fact label={uiText("Model")}>
          <Link
            href={`/models/${request.model_id}`}
            className="underline underline-offset-2 hover:text-foreground"
          >
            {uiText("Open Model")}
          </Link>
        </Fact>
      )}
      {request.jobs.length > 0 && (
        <Fact label={uiText("requests.prints")}>
          <JobStates jobs={request.jobs} />
        </Fact>
      )}
      {request.decline_message && (
        <Fact label={uiText("requests.reply")}>
          <span className="whitespace-pre-line">{request.decline_message}</span>
        </Fact>
      )}
    </dl>
  );
}

function JobStates({ jobs }: { jobs: PrintRequestRead["jobs"] }) {
  const counts = new Map<string, number>();
  for (const job of jobs) {
    const { label } = PRINT_JOB_PRESENTATION[job.state];
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  return [...counts].map(([label, count]) => `${count} ${label}`).join(" · ");
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="contents">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="wrap-anywhere">{children}</dd>
    </div>
  );
}

function DeclineRequest({
  request,
  busy,
  onBack,
  onDecline,
}: {
  request: PrintRequestRead;
  busy: boolean;
  onBack: () => void;
  onDecline: (message: string | null) => Promise<void>;
}) {
  const formId = useId();
  const messageId = useId();
  const [message, setMessage] = useState("");
  return (
    <Modal
      open
      onClose={onBack}
      dismissible={!busy}
      title={uiText("requests.declineTitle", { name: request.requester_name })}
      description={uiText("requests.declineHelp")}
      footer={
        <>
          <Button type="button" variant="outline" disabled={busy} onClick={onBack}>
            {uiText("Cancel")}
          </Button>
          <Button type="submit" form={formId} variant="destructive" loading={busy}>
            {uiText("requests.decline")}
          </Button>
        </>
      }
    >
      <form
        id={formId}
        onSubmit={(event) => {
          event.preventDefault();
          void onDecline(message.trim() || null);
        }}
      >
        <FormField label={uiText("sharing.message")} htmlFor={messageId} optional>
          <textarea
            id={messageId}
            data-autofocus
            rows={3}
            maxLength={500}
            value={message}
            onChange={(event) => setMessage(event.target.value)}
            className={cn(inputClasses, "h-auto resize-none py-2")}
          />
        </FormField>
      </form>
    </Modal>
  );
}
