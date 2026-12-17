import { useState, type ReactNode } from "react";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Files, Plus, Search } from "lucide-react";
import { PeriodLedger } from "./period-ledger";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ErrorState } from "@/components/ui/error-state";
import { Input, inputClasses } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { SettingsEmptyRow, SettingsRowMenu } from "@/components/settings-card";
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
import { exactMoneyTitle, formatMoney } from "@/lib/currency";
import { parseApiError, userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { vaultConfigOptions } from "@/lib/queries/settings-config";
import { getSessionVersion } from "@/lib/session-transport";
import { CommandFeedback } from "./command-feedback";
import { useExpenseCommand } from "./use-expense-command";
import { PeriodEditor } from "./period-editor";
import { LineValue } from "./selections";
import { TemplateEditor } from "./template-editor";
import { expenseCatalogKey } from "./queries";
import { catalogText, expenseCategories, expenseDate, periodSpan } from "./text";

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
  const [managing, setManaging] = useState(false);
  const [record, setRecord] = useState(false);
  const [receipt, setReceipt] = useState<ExpensePeriod | null>(null);
  const [catalogTime, setCatalogTime] = useState(() => new Date().toISOString());
  const refresh = () => {
    setCatalogTime(new Date().toISOString());
    void client.invalidateQueries({ queryKey: expenseCatalogKey });
  };

  return (
    <div className="grid min-w-0 grid-cols-1 gap-4">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-lg font-semibold">
            {catalogText(managing ? "templates" : "periods")}
          </h2>
          <p className="mt-1 text-sm text-muted-foreground">
            {catalogText(managing ? "templateHelp" : "periodHelp")}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" onClick={() => setManaging(!managing)}>
            {managing ? (
              <ArrowLeft aria-hidden className="size-4" />
            ) : (
              <Files aria-hidden className="size-4" />
            )}
            {catalogText(managing ? "periods" : "manage")}
          </Button>
          {managing ? (
            <Button size="sm" onClick={() => setAction({ kind: "edit", id: null })}>
              <Plus aria-hidden className="size-4" />
              {catalogText("newTemplate")}
            </Button>
          ) : (
            <Button size="sm" onClick={() => setRecord(true)}>
              <Plus aria-hidden className="size-4" />
              {catalogText("newPeriod")}
            </Button>
          )}
        </div>
      </header>
      {managing && <Templates at={catalogTime} onAction={setAction} />}
      <div hidden={managing}>
        <Periods onOpen={setReceipt} />
      </div>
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

const templateColumns =
  "grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 px-4 text-sm xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)_minmax(0,3fr)_minmax(0,3fr)_minmax(0,2fr)_2rem]";

function SearchBox({
  label,
  value,
  onChange,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <label className="grid w-full max-w-80 min-w-0 grid-cols-1 gap-1 text-sm">
      {label}
      <span className="relative">
        <Search
          className="pointer-events-none absolute start-3 top-2.5 size-4 text-muted-foreground"
          aria-hidden
        />
        <Input
          type="search"
          className="ps-9"
          maxLength={200}
          value={value}
          onChange={(event) => onChange(event.target.value)}
        />
      </span>
    </label>
  );
}

function Templates({ at, onAction }: { at: string; onAction: (action: TemplateAction) => void }) {
  const [search, setSearch] = useState("");
  const [archived, setArchived] = useState(false);
  const [category, setCategory] = useState<ExpenseCategory>();
  const [date, setDate] = useState("");
  const filters: Parameters<typeof listExpenseItems>[1] = {
    q: search.trim(),
    include_archived: archived ? "true" : undefined,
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
    <section
      id="expense-templates"
      aria-label={catalogText("templates")}
      className="grid min-w-0 grid-cols-1 gap-4"
    >
      <div className="flex flex-wrap items-end gap-3">
        <SearchBox label={catalogText("searchTemplates")} value={search} onChange={setSearch} />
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
        <label className="flex h-9 items-center gap-2 text-sm">
          <Checkbox checked={archived} onChange={setArchived} />
          {catalogText("showArchived")}
        </label>
        {(search || archived || category || date) && (
          <Button
            variant="ghost"
            onClick={() => {
              setSearch("");
              setArchived(false);
              setCategory(undefined);
              setDate("");
            }}
          >
            {uiText("Clear filters")}
          </Button>
        )}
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
        {items.length > 0 && (
          <div className="min-w-0 divide-y rounded-lg border border-border">
            <div
              className={
                templateColumns + " hidden rounded-t-lg bg-muted/40 py-2 font-medium xl:grid"
              }
              aria-hidden
            >
              <span>{catalogText("templateChoice")}</span>
              <span>{uiText("Category")}</span>
              <span>{catalogText("allowedScopes")}</span>
              <span>{catalogText("effectiveFrom")}</span>
              <span className="text-end">{catalogText("price")}</span>
            </div>
            {items.map((item) => (
              <div key={item.id} className={templateColumns + " py-3 wrap-anywhere"}>
                <div className="font-semibold">
                  {item.revision.line.label}
                  {item.archived_at && (
                    <span className="ms-2 font-normal text-muted-foreground">
                      {catalogText("archived")}
                    </span>
                  )}
                </div>
                <span>{catalogText(item.revision.line.category)}</span>
                <span>{item.revision.scopes.map((scope) => catalogText(scope)).join(" · ")}</span>
                <span className="text-muted-foreground">
                  {expenseDate(item.revision.effective_from)}
                </span>
                <span className="font-mono font-semibold tabular-nums xl:text-end">
                  <LineValue line={item.revision.line} currency={item.revision.currency} />
                </span>
                <div className="col-start-2 row-start-1 xl:col-auto xl:row-auto">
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
              </div>
            ))}
          </div>
        )}
      </PageContent>
    </section>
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
      description={
        <>
          <strong className="block wrap-anywhere">{item.revision.line.label}</strong>
          {catalogText("archiveHelp")}
        </>
      }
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

function Periods({ onOpen }: { onOpen: (period: ExpensePeriod) => void }) {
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
    <section
      id="period-expenses"
      aria-label={catalogText("periods")}
      className="grid min-w-0 grid-cols-1 gap-4"
    >
      <div className="flex flex-wrap items-end gap-3">
        <SearchBox label={catalogText("searchPeriods")} value={search} onChange={setSearch} />
        <label className="grid min-w-24 gap-1 text-sm">
          {uiText("Currency")}
          <Input
            className="w-28"
            maxLength={3}
            placeholder={uiText("All")}
            value={currency}
            aria-invalid={!!currency && !filters.currency}
            onChange={(event) =>
              setCurrency(event.target.value.toUpperCase().replace(/[^A-Z]/g, ""))
            }
          />
        </label>
        {(search || currency) && (
          <Button
            variant="ghost"
            onClick={() => {
              setSearch("");
              setCurrency("");
            }}
          >
            {uiText("Clear filters")}
          </Button>
        )}
        {currency && !filters.currency && (
          <p className="py-2 text-sm text-destructive">{catalogText("currencyHelp")}</p>
        )}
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
        {items.length > 0 && (
          <PeriodLedger
            key={JSON.stringify(filters)}
            items={items}
            onOpen={onOpen}
            partial={query.hasNextPage || !!query.error}
            filtered={!!(filters.q || filters.currency)}
          />
        )}
      </PageContent>
    </section>
  );
}

function PeriodReceipt({ receipt, onClose }: { receipt: ExpensePeriod; onClose: () => void }) {
  return (
    <Modal
      open
      title={receipt.reference}
      onClose={onClose}
      description={periodSpan(receipt.starts_at, receipt.ends_at)}
    >
      <p className="mb-3 text-sm text-muted-foreground">
        {catalogText("recordedOn", { date: expenseDate(receipt.effective_at) })}
      </p>
      <dl className="divide-y divide-border text-sm">
        {receipt.lines.map(({ expense, amount, position }) => (
          <div key={position} className="flex items-baseline justify-between gap-3 py-2">
            <dt className="min-w-0 wrap-anywhere">
              {expense.line.label}
              <br />
              <span className="text-muted-foreground">
                {catalogText(expense.line.category)} ·{" "}
                {expense.source === "catalog"
                  ? catalogText("templateSource")
                  : catalogText("manualSource")}
              </span>
            </dt>
            <dd
              className="shrink-0 font-mono tabular-nums"
              title={exactMoneyTitle(amount, receipt.currency)}
            >
              {formatMoney(amount, receipt.currency)}
            </dd>
          </div>
        ))}
        <div className="flex justify-between gap-3 pt-4 text-base font-semibold">
          <dt>{uiText("Total")}</dt>
          <dd
            className="shrink-0 font-mono tabular-nums"
            title={exactMoneyTitle(receipt.total, receipt.currency)}
          >
            {formatMoney(receipt.total, receipt.currency)}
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
