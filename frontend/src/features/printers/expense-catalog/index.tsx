import { useState, type ReactNode } from "react";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ErrorState } from "@/components/ui/error-state";
import { Input, inputClasses } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { SettingsCard, SettingsEmptyRow, SettingsRowMenu } from "@/components/settings-card";
import type { ExpenseCategory } from "@/lib/api/attempt-receipts";
import {
  listExpenseItems,
  listExpensePeriods,
  listExpenseVersions,
  updateExpenseItem,
  type ExpenseItem,
  type ExpensePeriod,
} from "@/lib/api/expense-catalog";
import { useAuth } from "@/lib/auth-context";
import { parseApiError, userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { currentLocale, uiText } from "@/lib/locale";
import { vaultConfigOptions } from "@/lib/queries/settings-config";
import { getSessionVersion } from "@/lib/session-transport";
import { CommandFeedback } from "./command-feedback";
import { useExpenseCommand } from "./use-expense-command";
import { PeriodEditor } from "./period-editor";
import { LineValue } from "./selections";
import { TemplateEditor } from "./template-editor";
import { expenseCatalogKey } from "./queries";
import { catalogText, expenseCategories, expenseDate } from "./text";

type TemplateAction =
  | { kind: "edit"; id: number | null }
  | { kind: "history"; item: ExpenseItem }
  | { kind: "archive"; item: ExpenseItem };

export function ExpenseCatalogPanel() {
  useUiLocale();
  const { user } = useAuth();
  return user?.is_superuser ? <Catalog key={`${user.id}:${getSessionVersion()}`} /> : null;
}

function Catalog() {
  const client = useQueryClient();
  const config = useQuery(vaultConfigOptions());
  const defaultCurrency = config.data?.currency ?? "";
  const [action, setAction] = useState<TemplateAction | null>(null);
  const [record, setRecord] = useState(false);
  const [receipt, setReceipt] = useState<ExpensePeriod | null>(null);
  const [catalogTime, setCatalogTime] = useState(() => new Date().toISOString());
  const refresh = () => {
    setCatalogTime(new Date().toISOString());
    void client.invalidateQueries({ queryKey: expenseCatalogKey });
  };

  return (
    <div className="grid items-start gap-4 xl:grid-cols-2">
      <Templates at={catalogTime} onAction={setAction} />
      <Periods onRecord={() => setRecord(true)} onOpen={setReceipt} />
      {action?.kind === "edit" && (
        <TemplateEditor
          key={action.id}
          id={action.id}
          defaultCurrency={defaultCurrency}
          onClose={() => setAction(null)}
          onReceipt={(item) => {
            // A newly scheduled concept has no list row until its first revision takes effect.
            refresh();
            setAction(
              Date.parse(item.revision.effective_from) > Date.now()
                ? { kind: "history", item }
                : null,
            );
          }}
        />
      )}
      {action?.kind === "history" && (
        <TemplateHistory item={action.item} onClose={() => setAction(null)} />
      )}
      {action?.kind === "archive" && (
        <ArchiveTemplate
          item={action.item}
          onClose={() => setAction(null)}
          onRefresh={() => {
            refresh();
            setAction(null);
          }}
        />
      )}
      {record && (
        <PeriodEditor
          defaultCurrency={defaultCurrency}
          onClose={() => setRecord(false)}
          onReceipt={(posted) => {
            setRecord(false);
            setReceipt(posted);
            void client.invalidateQueries({ queryKey: [...expenseCatalogKey, "periods"] });
          }}
        />
      )}
      {receipt && <PeriodReceipt receipt={receipt} onClose={() => setReceipt(null)} />}
    </div>
  );
}

function Templates({ at, onAction }: { at: string; onAction: (action: TemplateAction) => void }) {
  const [search, setSearch] = useState("");
  const [archived, setArchived] = useState(false);
  const [category, setCategory] = useState<ExpenseCategory>();
  const [date, setDate] = useState("");
  const filters = {
    q: search.trim(),
    include_archived: archived ? ("true" as const) : undefined,
    category,
    at: date ? new Date(date).toISOString() : at,
  };
  const query = useInfiniteQuery({
    queryKey: [...expenseCatalogKey, "templates", getSessionVersion(), filters],
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) => listExpenseItems(pageParam, filters, signal),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  const items = query.data?.pages.flatMap((page) => page.items) ?? [];

  return (
    <SettingsCard
      id="expense-templates"
      className="min-w-0 rounded-lg border bg-card p-5"
      description={catalogText("templateHelp")}
      title={catalogText("templates")}
      action={
        <Button variant="outline" size="sm" onClick={() => onAction({ kind: "edit", id: null })}>
          {catalogText("newTemplate")}
        </Button>
      }
    >
      <div className="flex flex-wrap items-end gap-3 border-t py-4">
        <label className="grid grow gap-1 text-sm">
          {catalogText("searchTemplates")}
          <Input
            type="search"
            maxLength={200}
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </label>
        <label className="grid gap-1 text-sm">
          {uiText("Category")}
          <select
            className={inputClasses}
            value={category ?? ""}
            onChange={(event) =>
              setCategory(expenseCategories.find((item) => item === event.target.value))
            }
          >
            <option value="">{catalogText("allCategories")}</option>
            {expenseCategories.map((item) => (
              <option key={item} value={item}>
                {catalogText(item)}
              </option>
            ))}
          </select>
        </label>
        <label className="grid gap-1 text-sm">
          {catalogText("viewAt")}
          <Input
            type="datetime-local"
            value={date}
            onChange={(event) => setDate(event.target.value)}
          />
        </label>
        <label className="flex items-center gap-2 pb-1 text-sm">
          <Checkbox checked={archived} onChange={setArchived} />
          {catalogText("showArchived")}
        </label>
      </div>
      <PageContent
        pending={query.isPending}
        error={query.error}
        retry={() => void query.refetch()}
        more={query.hasNextPage}
        busy={query.isFetching}
        next={() => void query.fetchNextPage()}
      >
        {!query.error && !items.length && (
          <SettingsEmptyRow>{catalogText("noTemplates")}</SettingsEmptyRow>
        )}
        {items.map((item) => (
          <div
            key={item.id}
            className="settings-list-row flex flex-wrap items-center justify-between gap-3 border-t border-border p-3"
          >
            <div className="min-w-0 text-sm wrap-anywhere">
              <p className="font-medium">{item.revision.line.label}</p>
              <p className="text-muted-foreground">
                <LineValue line={item.revision.line} currency={item.revision.currency} />
                {" · "}
                {catalogText(item.revision.line.category)}
                {item.archived_at && ` · ${catalogText("archived")}`}
              </p>
            </div>
            <SettingsRowMenu
              label={item.revision.line.label}
              items={[
                {
                  label: catalogText("viewHistory"),
                  onSelect: () => onAction({ kind: "history", item }),
                },
                ...(!item.archived_at
                  ? [
                      {
                        label: catalogText("editTemplate"),
                        onSelect: () => onAction({ kind: "edit", id: item.id }),
                      },
                      {
                        label: catalogText("archive"),
                        danger: true,
                        onSelect: () => onAction({ kind: "archive", item }),
                      },
                    ]
                  : []),
              ]}
            />
          </div>
        ))}
      </PageContent>
    </SettingsCard>
  );
}

function TemplateHistory({ item, onClose }: { item: ExpenseItem; onClose: () => void }) {
  const query = useInfiniteQuery({
    queryKey: [...expenseCatalogKey, "history", getSessionVersion(), item.id],
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) => listExpenseVersions(item.id, pageParam, signal),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  return (
    <Modal
      open
      onClose={onClose}
      title={catalogText("viewHistory")}
      description={item.revision.line.label}
    >
      {item.archived_at && (
        <p className="mb-3 text-sm text-muted-foreground">
          {catalogText("archived")} · {expenseDate(item.archived_at)}
        </p>
      )}
      <PageContent
        pending={query.isPending}
        error={query.error}
        retry={() => void query.refetch()}
        more={query.hasNextPage}
        busy={query.isFetching}
        next={() => void query.fetchNextPage()}
      >
        <ol className="divide-y divide-border">
          {query.data?.pages
            .flatMap(({ items }) => items)
            .map((revision) => (
              <li key={revision.id} className="grid gap-1 py-3 text-sm">
                <p className="font-medium">
                  {catalogText("historyEntry", {
                    version: revision.version,
                    date: expenseDate(revision.effective_from),
                  })}
                </p>
                <p>
                  {revision.line.label} ·{" "}
                  <LineValue line={revision.line} currency={revision.currency} />
                </p>
                <p className="text-muted-foreground">
                  {catalogText(revision.line.category)} ·{" "}
                  {revision.scopes.map((scope) => catalogText(scope)).join(" · ")}
                </p>
              </li>
            ))}
        </ol>
      </PageContent>
    </Modal>
  );
}

function ArchiveTemplate({
  item,
  onClose,
  onRefresh,
}: {
  item: ExpenseItem;
  onClose: () => void;
  onRefresh: () => void;
}) {
  const command = useExpenseCommand(onRefresh);
  const conflict = command.error && parseApiError(command.error).status === 412;
  return (
    <Modal
      open
      variant="confirmation"
      title={catalogText("archivePrompt")}
      description={catalogText("archiveHelp")}
      onClose={onClose}
      dismissible={!command.locked}
      footer={
        <div className="flex justify-end gap-2">
          <Button
            type="button"
            variant="outline"
            disabled={command.locked}
            data-autofocus=""
            onClick={onClose}
          >
            {uiText("Cancel")}
          </Button>
          {conflict ? (
            <Button type="button" onClick={onRefresh}>
              {catalogText("reviewRevision")}
            </Button>
          ) : (
            <Button
              type="button"
              variant="destructive"
              loading={command.pending}
              disabled={command.locked}
              onClick={() =>
                command.run((key) =>
                  updateExpenseItem(item.id, { action: "archive", version: item.version }, key),
                )
              }
            >
              {catalogText("archive")}
            </Button>
          )}
        </div>
      }
    >
      <CommandFeedback error={command.error} uncertain={command.uncertain} retry={command.retry} />
    </Modal>
  );
}

function Periods({
  onRecord,
  onOpen,
}: {
  onRecord: () => void;
  onOpen: (period: ExpensePeriod) => void;
}) {
  const [search, setSearch] = useState("");
  const [currency, setCurrency] = useState("");
  const filters = {
    q: search.trim(),
    currency: /^[A-Z]{3}$/.test(currency) ? currency : undefined,
  };
  const query = useInfiniteQuery({
    queryKey: [...expenseCatalogKey, "periods", getSessionVersion(), filters],
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) => listExpensePeriods(pageParam, filters, signal),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  const items = query.data?.pages.flatMap((page) => page.items) ?? [];

  return (
    <SettingsCard
      id="period-expenses"
      className="min-w-0 rounded-lg border bg-card p-5"
      description={catalogText("periodHelp")}
      title={catalogText("periods")}
      action={
        <Button size="sm" onClick={onRecord}>
          {catalogText("newPeriod")}
        </Button>
      }
    >
      <div className="flex flex-wrap gap-3 border-t py-4">
        <label className="grid grow gap-1 text-sm">
          {catalogText("searchPeriods")}
          <Input
            type="search"
            maxLength={200}
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </label>
        <label className="grid w-24 gap-1 text-sm">
          {uiText("Currency")}
          <Input
            maxLength={3}
            value={currency}
            onChange={(event) => setCurrency(event.target.value.toUpperCase())}
          />
        </label>
      </div>
      <PageContent
        pending={query.isPending}
        error={query.error}
        retry={() => void query.refetch()}
        more={query.hasNextPage}
        busy={query.isFetching}
        next={() => void query.fetchNextPage()}
      >
        {!query.error && !items.length && (
          <SettingsEmptyRow>{catalogText("noPeriods")}</SettingsEmptyRow>
        )}
        {items.map((item) => (
          <div
            key={item.id}
            className="settings-list-row flex flex-wrap items-center justify-between gap-3 border-t border-border p-3"
          >
            <div className="min-w-0 text-sm wrap-anywhere">
              <p className="font-medium">{item.reference}</p>
              <p className="text-muted-foreground">{expenseDate(item.effective_at)}</p>
            </div>
            <span
              className="ms-auto font-medium tabular-nums"
              title={item.total + " " + item.currency}
            >
              {new Intl.NumberFormat(currentLocale(), {
                style: "currency",
                currency: item.currency,
                currencyDisplay: "code",
                maximumFractionDigits: 6,
              }).format(Number(item.total))}
            </span>
            <Button type="button" size="sm" variant="outline" onClick={() => onOpen(item)}>
              {catalogText("details")}
            </Button>
          </div>
        ))}
      </PageContent>
    </SettingsCard>
  );
}

function PeriodReceipt({ receipt, onClose }: { receipt: ExpensePeriod; onClose: () => void }) {
  return (
    <Modal
      open
      title={receipt.reference}
      onClose={onClose}
      description={catalogText("dates", {
        start: expenseDate(receipt.starts_at),
        end: expenseDate(receipt.ends_at),
      })}
    >
      <p className="mb-3 text-sm text-muted-foreground">
        {catalogText("recordedOn", { date: expenseDate(receipt.effective_at) })}
      </p>
      <dl className="divide-y divide-border text-sm">
        {receipt.lines.map(({ expense, amount, position }) => (
          <div key={position} className="flex items-baseline justify-between gap-3 py-2">
            <dt>
              {expense.line.label}
              <br />
              <span className="text-muted-foreground">
                {expense.source === "catalog"
                  ? catalogText("templateSource", { id: expense.item_id, version: expense.version })
                  : catalogText("manualSource")}
              </span>
            </dt>
            <dd className="tabular-nums">
              {amount} {receipt.currency}
            </dd>
          </div>
        ))}
        <div className="flex justify-between gap-3 py-2 font-semibold">
          <dt>{uiText("Total")}</dt>
          <dd className="tabular-nums">
            {receipt.total} {receipt.currency}
          </dd>
        </div>
      </dl>
    </Modal>
  );
}

function PageContent({
  pending,
  error,
  retry,
  more,
  busy,
  next,
  children,
}: {
  pending: boolean;
  error: Error | null;
  retry: () => void;
  more: boolean;
  busy: boolean;
  next: () => void;
  children: ReactNode;
}) {
  if (pending)
    return (
      <p role="status" className="p-3 text-sm">
        {uiText("Loading")}
      </p>
    );
  return (
    <>
      {children}
      {error && <ErrorState className="m-3" message={userMessage(error)} onRetry={retry} />}
      {more && (
        <div className="p-3">
          <Button type="button" variant="outline" size="sm" disabled={busy} onClick={next}>
            {catalogText("loadMore")}
          </Button>
        </div>
      )}
    </>
  );
}
