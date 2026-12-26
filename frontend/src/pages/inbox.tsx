import { FieldErrors } from "@/components/ui/field-errors";
import { useFormValidation } from "@/lib/form-validation";
import { ImportRow } from "./inbox-row";
import { inboxCanImport } from "./inbox-summary";
import { useCallback, useId, useMemo, useRef, useState, type FormEvent } from "react";
import { FileCheck2, Inbox, Link2, RefreshCw } from "lucide-react";

import { ErrorState } from "@/components/ui/error-state";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { EmptyState } from "@/components/ui/empty-state";
import { PageContainer } from "@/components/ui/page-container";
import { PageHeader } from "@/components/ui/page-header";
import { Skeleton } from "@/components/ui/skeleton";
import { TabBar } from "@/components/ui/tabs";
import {
  batchPendingImports,
  dismissPendingImport,
  listPendingImports,
  retryPendingImport,
} from "@/lib/api";
import { inboxApi, useInboxSnapshot, useInboxCommands } from "@/lib/queries/inbox";
import { timeAgo } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { userMessage } from "@/lib/errors";
import { useRouter } from "@/lib/navigation";
import { useI18n } from "@/lib/i18n";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { InboxItem } from "@/types";

const EAGER_ROW_LIMIT = 100;

export interface InboxPageDeps {
  listPendingImports: typeof listPendingImports;
  capturePendingImport?: typeof inboxApi.capturePendingImport;
  retryPendingImport: typeof retryPendingImport;
  dismissPendingImport: typeof dismissPendingImport;
  batchPendingImports: typeof batchPendingImports;
}

const inboxPageDeps: InboxPageDeps = {
  listPendingImports,
  retryPendingImport,
  dismissPendingImport,
  batchPendingImports,
};

const EMPTY_INBOX: InboxItem[] = [];

type InboxTab = "queue" | "completed";

function useImportSelection(batch: ReturnType<typeof useInboxCommands>["batch"]["mutateAsync"]) {
  const { t } = useI18n();
  const [selected, setSelected] = useState<number[]>([]);
  const selectedIds = useMemo(() => new Set(selected), [selected]);
  const selectItem = useCallback((id: number) => {
    setSelected((current) =>
      current.includes(id) ? current.filter((item) => item !== id) : [...current, id],
    );
  }, []);
  const importItems = useCallback(
    async (ids: number[]) => {
      const session = getSessionVersion();
      try {
        const results = await batch({
          session,
          payload: {
            item_ids: ids,
            action: "import",
            use_default_destination: true,
          },
        });
        if (getSessionVersion() === session) {
          const started = new Set(
            results
              .filter((item) => item.state === "importing" || item.state === "completed")
              .map((item) => item.id),
          );
          setSelected((current) => current.filter((id) => !started.has(id)));
          if (results.some((item) => item.state === "review")) toast.error(t("inbox.needsReview"));
        }
      } catch (error) {
        if (getSessionVersion() === session) toast.error(error);
      }
    },
    [batch, t],
  );
  return { selectedIds, selectItem, importItems };
}

export default function InboxPage({ deps = inboxPageDeps }: { deps?: InboxPageDeps }) {
  const { t } = useI18n();
  const snapshot = useInboxSnapshot(deps);
  const commands = useInboxCommands({ ...inboxApi, ...deps });
  const router = useRouter();
  const sourceUrlId = useId();
  const captureFormId = useId();
  const captureValidation = useFormValidation();
  const captureInFlight = useRef(false);
  const [addUrlOpen, setAddUrlOpen] = useState(false);
  const [sourceUrl, setSourceUrl] = useState("");
  const items = snapshot.data ?? EMPTY_INBOX;
  const loading = snapshot.isPending;
  const [activeTab, setActiveTab] = useState<InboxTab>("queue");
  const [deleteTarget, setDeleteTarget] = useState<InboxItem | null>(null);
  const [deletingId, setDeletingId] = useState<number | null>(null);
  const [clearCompletedOpen, setClearCompletedOpen] = useState(false);
  const [clearingCompleted, setClearingCompleted] = useState(false);
  const groups = useMemo(
    () => ({
      queue: items.filter((item) => item.state !== "completed" && item.state !== "dismissed"),
      done: items.filter((item) => item.state === "completed"),
    }),
    [items],
  );

  const { mutateAsync: retry } = commands.retry;
  const retryItem = useCallback(
    (id: number) => retry({ id, session: getSessionVersion() }),
    [retry],
  );
  const { selectedIds, selectItem, importItems } = useImportSelection(commands.batch.mutateAsync);
  const selectedReady = groups.queue.filter(
    (item) => selectedIds.has(item.id) && inboxCanImport(item),
  );
  function closeAddUrl() {
    if (captureInFlight.current) return;
    setAddUrlOpen(false);
    setSourceUrl("");
  }

  async function submitCapture(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const url = sourceUrl.trim();
    if (!url || captureInFlight.current) return;
    captureInFlight.current = true;
    const session = getSessionVersion();
    try {
      const item = await commands.capture.mutateAsync({ url, session });
      if (getSessionVersion() !== session) return;
      toast.success(uiText("Captured URL. Review it before importing."));
      captureInFlight.current = false;
      closeAddUrl();
      router.push(`/inbox/${item.id}`);
    } catch (error) {
      if (getSessionVersion() === session) toast.error(error);
    } finally {
      captureInFlight.current = false;
    }
  }

  async function deleteImport() {
    if (!deleteTarget) return;
    setDeletingId(deleteTarget.id);
    const session = getSessionVersion();
    try {
      await commands.dismiss.mutateAsync({ id: deleteTarget.id, session });
      if (getSessionVersion() !== session) return;
      setDeleteTarget(null);
      toast.success(t("inbox.deleteSuccess"));
    } catch (error) {
      if (getSessionVersion() === session) toast.error(error);
    } finally {
      if (getSessionVersion() === session) setDeletingId(null);
    }
  }

  async function clearCompleted() {
    const itemIds = groups.done.map((item) => item.id);
    if (!itemIds.length) {
      setClearCompletedOpen(false);
      return;
    }
    setClearingCompleted(true);
    const session = getSessionVersion();
    try {
      await commands.batch.mutateAsync({
        payload: { item_ids: itemIds, action: "dismiss" },
        session,
      });
      if (getSessionVersion() !== session) return;
      setClearCompletedOpen(false);
      toast.success(t("inbox.clearCompletedSuccess"));
    } catch (error) {
      if (getSessionVersion() === session) toast.error(error);
    } finally {
      if (getSessionVersion() === session) setClearingCompleted(false);
    }
  }

  const visibleItems = activeTab === "queue" ? groups.queue : groups.done;

  return (
    <PageContainer>
      <PageHeader
        title={t("inbox.title")}
        description={t("inbox.description")}
        actions={
          <>
            <Button
              variant="outline"
              size="sm"
              loading={snapshot.isFetching}
              onClick={() => void snapshot.refetch()}
            >
              <RefreshCw className="h-4 w-4" aria-hidden />
              {uiText("Refresh")}
            </Button>
            <Button
              size="sm"
              variant={activeTab === "queue" && selectedReady.length > 0 ? "outline" : "default"}
              onClick={() => setAddUrlOpen(true)}
            >
              <Link2 className="h-4 w-4" aria-hidden />
              {t("inbox.addUrl")}
            </Button>
          </>
        }
      />
      <Card className="overflow-hidden">
        <div className="flex flex-col gap-3 border-b border-border px-5 py-3 sm:flex-row sm:items-center sm:justify-between">
          <TabBar
            variant="framed"
            tabs={[
              {
                key: "queue",
                label: (
                  <>
                    {t("inbox.queue")} ·
                    <span className="font-normal text-muted-foreground">{groups.queue.length}</span>
                  </>
                ),
              },
              {
                key: "completed",
                label: (
                  <>
                    {t("inbox.completed")} ·
                    <span className="font-normal text-muted-foreground">{groups.done.length}</span>
                  </>
                ),
              },
            ]}
            active={activeTab}
            onChange={setActiveTab}
          />
          {activeTab === "queue" && selectedReady.length > 0 && (
            <Button
              size="xs"
              onClick={() => void importItems(selectedReady.map((item) => item.id))}
            >
              {t("inbox.importSelected")}
            </Button>
          )}
          {groups.done.length > 0 && activeTab === "completed" && (
            <Button
              type="button"
              size="xs"
              variant="danger"
              onClick={() => setClearCompletedOpen(true)}
            >
              {t("inbox.clearCompleted")}
            </Button>
          )}
        </div>
        <>
          <div className="px-5 pb-2 pt-5">
            <div className="min-w-0">
              <h2 className="text-sm font-semibold text-foreground">
                {activeTab === "queue" ? t("inbox.queueTitle") : t("inbox.completed")}
              </h2>
            </div>
          </div>
          {snapshot.isError ? (
            <ErrorState
              layout="block"
              message={userMessage(snapshot.error)}
              retryLabel={t("inbox.retry")}
              onRetry={() => void snapshot.refetch()}
            />
          ) : loading ? (
            <div aria-label={t("inbox.loading")} className="space-y-3 p-5">
              <Skeleton className="h-14 w-full" />
              <Skeleton className="h-14 w-full" />
            </div>
          ) : visibleItems.length ? (
            <ul
              aria-label={activeTab === "queue" ? t("inbox.queueTitle") : t("inbox.completed")}
              className="divide-y divide-border"
            >
              {visibleItems.map((item) => (
                <ImportRow
                  key={item.id}
                  item={item}
                  deferRendering={visibleItems.length > EAGER_ROW_LIMIT}
                  age={timeAgo(item.completed_at || item.created_at)}
                  retry={retryItem}
                  deleting={deletingId === item.id}
                  onDelete={setDeleteTarget}
                  selected={selectedIds.has(item.id)}
                  onSelect={selectItem}
                  onImport={importItems}
                />
              ))}
            </ul>
          ) : (
            <EmptyState
              className="min-h-56 rounded-none border-0 shadow-none"
              icon={activeTab === "queue" ? Inbox : FileCheck2}
              title={
                activeTab === "queue" ? t("inbox.emptyQueueTitle") : t("inbox.emptyCompletedTitle")
              }
              description={
                activeTab === "queue" ? t("inbox.startHelp") : t("inbox.emptyCompletedDescription")
              }
            />
          )}
        </>
      </Card>
      <Modal
        open={addUrlOpen}
        onClose={closeAddUrl}
        title={t("inbox.addUrl")}
        className="max-w-md"
        footer={
          <>
            <Button
              type="button"
              variant="outline"
              disabled={commands.capture.isPending}
              onClick={closeAddUrl}
            >
              {uiText("Cancel")}
            </Button>
            <Button
              type="submit"
              form={captureFormId}
              disabled={commands.capture.isPending}
              loading={commands.capture.isPending}
            >
              {uiText("Capture for review")}
            </Button>
          </>
        }
      >
        <form
          id={captureFormId}
          {...captureValidation.formProps}
          onSubmit={(event) => captureValidation.handle(event, submitCapture)}
        >
          <FieldErrors errors={captureValidation.errors}>
            <FormField
              label={uiText("Source URL")}
              htmlFor={sourceUrlId}
              hintId={`${sourceUrlId}-hint`}
              hint={
                <>
                  {uiText("Model page, collection, or direct .stl/.zip link")}
                  <span className="mt-1 block">
                    {uiText(
                      "Create a durable capture, then review its files and confirm or change the collection and tags.",
                    )}
                  </span>
                </>
              }
            >
              <Input
                id={sourceUrlId}
                type="url"
                inputMode="url"
                required
                value={sourceUrl}
                readOnly={commands.capture.isPending}
                onChange={(event) => setSourceUrl(event.target.value)}
                aria-describedby={`${sourceUrlId}-hint`}
              />
            </FormField>
          </FieldErrors>
        </form>
      </Modal>
      <ConfirmModal
        open={deleteTarget !== null}
        onClose={() => setDeleteTarget(null)}
        onConfirm={() => void deleteImport()}
        title={
          deleteTarget?.state === "completed"
            ? t("inbox.deleteCompletedTitle")
            : t("inbox.deleteTitle")
        }
        description={
          deleteTarget?.state === "completed"
            ? t("inbox.deleteCompletedDescription")
            : t("inbox.deleteDescription")
        }
        confirmLabel={t("inbox.deleteConfirm")}
        busy={deletingId !== null}
      />
      <ConfirmModal
        open={clearCompletedOpen}
        onClose={() => setClearCompletedOpen(false)}
        onConfirm={() => void clearCompleted()}
        title={t("inbox.clearCompletedTitle")}
        description={t("inbox.clearCompletedDescription", {
          count: String(groups.done.length),
        })}
        confirmLabel={t("inbox.clearCompleted")}
        busy={clearingCompleted}
      />
    </PageContainer>
  );
}
