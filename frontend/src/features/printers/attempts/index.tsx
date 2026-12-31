/* eslint-disable react-refresh/only-export-components */
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import {
  listProductionAttempts,
  listReceiptRevisions,
  readAttemptEnergy,
  readAttemptReceipt,
  readAttemptProposal,
  type AttemptReceipt,
  type ProductionAttempt,
} from "@/lib/api/attempt-receipts";
import { onAuthChange } from "@/lib/auth";
import { useAuth } from "@/lib/auth-context";
import { parseApiError } from "@/lib/errors";
import { formatDuration, formatNumber } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import type { PrintJobRead } from "@/types";
import { expenseText as text } from "../expense-lines/text";
import { printDuration } from "../print-duration";
import { printErrorText } from "../print-error";
import { EnergyDetails, Facts, ReceiptDetails } from "./details";
import { receiptReadError, receiptState, recordedDate } from "./presentation";
import { ReceiptEditor } from "./receipt-editor";

export { printDuration, recordedDate };

type EarlierTarget = NonNullable<PrintJobRead["earlier_attempts"]>[number];

const outcomes = {
  queued: "Queued",
  uploading: "Uploading",
  started: "Started",
  printing: "Printing",
  paused: "Paused",
  completed: "Completed",
  cancelled: "Cancelled",
  failed: "Failed",
} as const satisfies Record<ProductionAttempt["state"], string>;

const readPolicy = {
  staleTime: 0,
  retry: false,
  gcTime: 0,
  refetchOnWindowFocus: false,
  refetchOnReconnect: false,
};

function attemptLabel(attempt: ProductionAttempt) {
  return text("Attempt {value1}", { value1: formatNumber(attempt.ordinal) });
}

function ReadStatus({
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
      <div className="grid justify-items-start gap-2">
        <p role="alert" className="text-sm text-destructive">
          {receiptReadError(error)}
        </p>
        <Button type="button" size="sm" variant="outline" onClick={retry}>
          {uiText("Retry")}
        </Button>
      </div>
    );
  return children;
}

function More({ pending, onMore }: { pending: boolean; onMore: () => void }) {
  return (
    <Button size="sm" variant="outline" disabled={pending} onClick={onMore}>
      {pending ? uiText("Loading...") : text("Load more")}
    </Button>
  );
}

function RevisionHistory({ scope, receiptId }: { scope: string; receiptId: number }) {
  const [selected, setSelected] = useState<number | null>(null);
  const first: number | null = null;
  const query = useInfiniteQuery({
    ...readPolicy,
    queryKey: ["attempt-receipts", scope, "history", receiptId],
    initialPageParam: first,
    queryFn: ({ pageParam, signal }: { pageParam: number | null; signal: AbortSignal }) =>
      listReceiptRevisions(receiptId, pageParam, signal),
    getNextPageParam: (last) => last.next_cursor,
  });
  const revisions = query.data?.pages.flatMap((page) => page.items) ?? [];
  const revision = revisions.find((item) => item.receipt_id === selected);
  const paginationFailed = query.isFetchNextPageError;
  return (
    <div className="grid gap-3 rounded-md border border-border p-3">
      <ReadStatus
        pending={query.isPending}
        error={paginationFailed ? null : query.error}
        retry={() => void query.refetch()}
      >
        {revisions.length === 0 && (
          <p className="text-sm text-muted-foreground">{text("No saved revisions")}</p>
        )}
        <ul className="divide-y divide-border">
          {revisions.map((item) => (
            <li key={item.version} className="py-1">
              <Button
                variant="ghost"
                size="sm"
                className="h-auto min-h-8 w-full justify-start whitespace-normal text-start aria-pressed:bg-accent aria-pressed:text-accent-foreground"
                aria-pressed={item.receipt_id === selected}
                onClick={() => setSelected(item.receipt_id)}
              >
                {text("Revision {value1}", { value1: formatNumber(item.version) })} ·{" "}
                {receiptState(item.state)} · {recordedDate(item.created_at)}
              </Button>
            </li>
          ))}
        </ul>
        {paginationFailed && (
          <p role="alert" className="text-sm text-destructive">
            {receiptReadError(query.error)}
          </p>
        )}
        {query.hasNextPage && (
          <More pending={query.isFetchingNextPage} onMore={() => void query.fetchNextPage()} />
        )}
        {revision && <ReceiptDetails receipt={revision} />}
      </ReadStatus>
    </div>
  );
}

function PrivateReceipt({
  scope,
  attemptId,
  onBusy,
}: {
  scope: string;
  attemptId: number;
  onBusy: (busy: boolean) => void;
}) {
  const client = useQueryClient();
  const overview = useRef<HTMLDivElement>(null);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [savedVersion, setSavedVersion] = useState<number | null>(null);
  const key = ["attempt-receipts", scope, "cost", attemptId] as const;
  const query = useQuery({
    ...readPolicy,
    queryKey: key,
    queryFn: ({ signal }) => readAttemptReceipt(attemptId, signal),
  });

  const proposal = useQuery({
    ...readPolicy,
    queryKey: [...key, "proposal", query.data?.version],
    enabled: query.isSuccess && query.data.state !== "provisional",
    queryFn: ({ signal }) => readAttemptProposal(attemptId, signal),
  });

  function changeBusy(next: boolean) {
    setBusy(next);
    onBusy(next);
  }
  function saved(value: AttemptReceipt) {
    client.setQueryData(key, value);
    setSavedVersion(value.version);
    setEditing(false);
    overview.current?.focus();
    void client.invalidateQueries({ queryKey: key });
  }

  const receipt = query.data;
  const status = query.error ? parseApiError(query.error).status : null;
  if (!receipt || status === 401 || status === 403 || status === 404) {
    return (
      <ReadStatus pending={query.isPending} error={query.error} retry={() => void query.refetch()}>
        {null}
      </ReadStatus>
    );
  }

  return (
    <>
      {query.error && !editing && (
        <ReadStatus pending={false} error={query.error} retry={() => void query.refetch()}>
          {null}
        </ReadStatus>
      )}
      {savedVersion !== null && (
        <p role="status" className="text-sm font-medium">
          {text("Saved receipt revision {value1}.", { value1: formatNumber(savedVersion) })}
        </p>
      )}
      <div ref={overview} tabIndex={-1}>
        <ReceiptDetails receipt={receipt} />
      </div>
      <div className="flex flex-wrap gap-2">
        {!editing && (
          <Button
            size="sm"
            disabled={query.isFetching || Boolean(query.error)}
            onClick={() => {
              setEditing(true);
              setSavedVersion(null);
            }}
          >
            {receipt.state === "provisional" ? text("Reconcile attempt") : text("Correct receipt")}
          </Button>
        )}
        {receipt.receipt_id !== null && (
          <Button
            size="sm"
            variant="outline"
            aria-expanded={historyOpen}
            onClick={() => setHistoryOpen(!historyOpen)}
          >
            {text("Receipt history")}
          </Button>
        )}
      </div>
      {historyOpen && receipt.receipt_id !== null && (
        <RevisionHistory key={receipt.receipt_id} scope={scope} receiptId={receipt.receipt_id} />
      )}
      {proposal.error && query.isSuccess && receipt.state !== "provisional" && (
        <ReadStatus pending={false} error={proposal.error} retry={() => void proposal.refetch()}>
          {null}
        </ReadStatus>
      )}
      {editing && (
        <ReceiptEditor
          receipt={receipt}
          proposal={proposal.isSuccess ? proposal.data : null}
          onCancel={() => {
            if (!busy) setEditing(false);
          }}
          onBusy={changeBusy}
          onSaved={saved}
          onReload={async () => {
            const result = await query.refetch();
            if (result.isSuccess) {
              if (result.data.state !== "provisional")
                void client.invalidateQueries({ queryKey: [...key, "proposal"] });
              overview.current?.focus();
            }
            return result.isSuccess;
          }}
        />
      )}
    </>
  );
}

function PublicEnergy({ scope, attemptId }: { scope: string; attemptId: number }) {
  const query = useQuery({
    ...readPolicy,
    queryKey: ["attempt-receipts", scope, "energy", attemptId],
    queryFn: ({ signal }) => readAttemptEnergy(attemptId, signal),
  });
  return (
    <ReadStatus pending={query.isPending} error={query.error} retry={() => void query.refetch()}>
      {query.data && <EnergyDetails energy={query.data} />}
    </ReadStatus>
  );
}

function EarlierTargets({ targets }: { targets: readonly EarlierTarget[] }) {
  const id = useId();
  return (
    <section className="grid gap-2">
      <h3 id={id} className="text-base font-semibold">
        {uiText("attempts.earlierTitle")}
      </h3>
      <ul aria-labelledby={id} className="divide-y divide-border rounded-md border border-border">
        {targets.map((target) => (
          <li key={`${target.printer_id}-${target.failed_at}`} className="grid gap-0.5 p-3 text-sm">
            <span className="flex flex-wrap justify-between gap-x-4 gap-y-1">
              <span className="font-medium wrap-anywhere">
                {target.printer_name ?? uiText("Printer")}
              </span>
              <span className="text-xs text-muted-foreground">
                {recordedDate(target.failed_at)}
              </span>
            </span>
            <span className="text-muted-foreground wrap-anywhere">
              {target.error === null
                ? uiText("queue.failureUnknown")
                : printErrorText(target.error)}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function JobAttempts({
  jobId,
  triedBefore,
  scope,
  admin,
  onBusy,
  busy,
}: {
  jobId: number;
  triedBefore: boolean;
  scope: string;
  admin: boolean;
  onBusy: (busy: boolean) => void;
  busy: boolean;
}) {
  const [selected, setSelected] = useState<number | null>(null);
  const query = useInfiniteQuery({
    ...readPolicy,
    queryKey: ["attempt-receipts", scope, "attempts", jobId],
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) => listProductionAttempts(jobId, pageParam, signal),
    getNextPageParam: (last) => last.next_cursor,
  });
  const attempts = query.data?.pages.flatMap((page) => page.items) ?? [];
  const attempt = attempts.find((item) => item.id === selected);
  const elapsed = attempt ? printDuration(attempt) : null;
  const paginationFailed = query.isFetchNextPageError;
  return (
    <ReadStatus
      pending={query.isPending}
      error={paginationFailed ? null : query.error}
      retry={() => void query.refetch()}
    >
      {attempts.length === 0 ? (
        !triedBefore && <p className="text-sm text-muted-foreground">{text("attempts.none")}</p>
      ) : (
        <div className="grid gap-5 lg:grid-cols-4">
          <div className="grid content-start gap-3">
            <ul className="divide-y divide-border rounded-md border border-border">
              {attempts.map((item) => (
                <li key={item.id} className="p-1">
                  <Button
                    size="sm"
                    className="h-auto w-full flex-col items-start gap-1 px-2 py-2 whitespace-normal text-start aria-pressed:bg-accent aria-pressed:text-accent-foreground"
                    variant="ghost"
                    aria-pressed={item.id === selected}
                    disabled={busy}
                    onClick={() => setSelected(item.id)}
                  >
                    <span>
                      {attemptLabel(item)} · {uiText(outcomes[item.state])}
                    </span>
                    {item.finished_at && (
                      <span className="text-xs font-normal opacity-90">
                        {recordedDate(item.finished_at)}
                      </span>
                    )}
                  </Button>
                </li>
              ))}
            </ul>
            {paginationFailed && (
              <p role="alert" className="text-sm text-destructive">
                {receiptReadError(query.error)}
              </p>
            )}
            {query.hasNextPage && (
              <More pending={query.isFetchingNextPage} onMore={() => void query.fetchNextPage()} />
            )}
          </div>
          {attempt ? (
            <div className="grid min-w-0 content-start gap-4 lg:col-span-3" key={attempt.id}>
              <section className="grid gap-3 border-b border-border pb-4">
                <h3 className="text-base font-semibold">
                  {attemptLabel(attempt)} · {uiText(outcomes[attempt.state])}
                </h3>
                <Facts
                  fields={[
                    [uiText("Started"), recordedDate(attempt.started_at)],
                    [uiText("Finished"), recordedDate(attempt.finished_at)],
                    [
                      uiText("Duration"),
                      elapsed === null ? uiText("Not recorded") : formatDuration(elapsed),
                    ],
                    [
                      text("Plate index"),
                      attempt.plate_index === null
                        ? uiText("Not recorded")
                        : formatNumber(attempt.plate_index),
                    ],
                  ]}
                />
              </section>
              {admin ? (
                <PrivateReceipt scope={scope} attemptId={attempt.id} onBusy={onBusy} />
              ) : (
                <PublicEnergy scope={scope} attemptId={attempt.id} />
              )}
            </div>
          ) : (
            <p className="text-sm text-muted-foreground lg:col-span-3">
              {text("Select an attempt to see its details.")}
            </p>
          )}
        </div>
      )}
    </ReadStatus>
  );
}

function AttemptHistoryDialog({
  jobId,
  earlier,
  scope,
  admin,
  open,
  onClose,
}: {
  jobId: number;
  earlier: readonly EarlierTarget[];
  scope: string;
  admin: boolean;
  open: boolean;
  onClose: () => void;
}) {
  const [busy, setBusy] = useState(false);
  return (
    <Modal
      open={open}
      onClose={onClose}
      dismissible={!busy}
      title={text("Attempt history")}
      description={uiText("Run #{value1}", { value1: formatNumber(jobId) })}
      className="max-w-5xl"
    >
      {open && (
        <div className="grid gap-5">
          {earlier.length > 0 && <EarlierTargets targets={earlier} />}
          <JobAttempts
            jobId={jobId}
            triedBefore={earlier.length > 0}
            scope={scope}
            admin={admin}
            onBusy={setBusy}
            busy={busy}
          />
        </div>
      )}
    </Modal>
  );
}

export function AttemptHistoryAction({
  jobId,
  earlier = [],
}: {
  jobId: number;
  earlier?: readonly EarlierTarget[];
}) {
  useUiLocale();
  const { user } = useAuth();
  const version = useSyncExternalStore(onAuthChange, getSessionVersion, () => 0);
  const scope = `${user?.id}:${version}:${user?.is_superuser}`;
  const [opened, setOpened] = useState<string | null>(null);
  const target = `${scope}:${jobId}`;
  if (!user) return null;
  return (
    <>
      <Button size="xs" variant="outline" onClick={() => setOpened(target)} aria-haspopup="dialog">
        {text("Attempt history")}
      </Button>
      <AttemptHistoryDialog
        key={target}
        jobId={jobId}
        earlier={earlier}
        scope={scope}
        admin={user.is_superuser}
        open={opened === target}
        onClose={() => setOpened(null)}
      />
    </>
  );
}
