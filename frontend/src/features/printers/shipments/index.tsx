import { cn } from "@/lib/utils";
import { Link } from "@/lib/link";
import { EmptyState } from "@/components/ui/empty-state";
import { useQueryClient } from "@tanstack/react-query";
import { History as HistoryIcon, Plus, RefreshCw, Search, Truck } from "lucide-react";
import { useId, useState, useSyncExternalStore } from "react";
import { Button } from "@/components/ui/button";
import { Chip } from "@/components/ui/chip";
import { ErrorState } from "@/components/ui/error-state";
import { Input, inputClasses } from "@/components/ui/input";
import type { ShipmentRead, ShipmentSummary } from "@/lib/api/shipments";
import { onAuthChange } from "@/lib/auth";
import { useAuth } from "@/lib/auth-context";
import { useUiLocale } from "@/lib/i18n";
import { currentLocale, uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import { formatMoney } from "@/lib/currency";

import { ShipmentFlow, type ShipmentTask } from "./flow";
import { shipmentText as text } from "./presentation";
import { MorePages, ReadState } from "./read-state";
import {
  ShipmentAccessContext,
  useLotAvailability,
  useLotName,
  useShipment,
  useShipmentAccess,
  useShipmentHistory,
  useShipmentPage,
} from "./queries";
import { Receipt, StockShortage } from "./receipt";

const states: ShipmentSummary["state"][] = ["draft", "reserved", "dispatched", "cancelled"];

const operation = {
  create: "created",
  patch: "edited",
  reserve: "reserved",
  dispatch: "dispatched",
  cancel: "cancelled",
  replace: "replaced",
  return: "returned",
  credit: "credited",
} satisfies Record<ShipmentRead["change"]["operation"], Parameters<typeof text>[0]>;

function shipmentName(shipment: ShipmentSummary) {
  return shipment.reference ?? text("noReference");
}

function timestamp(value: string) {
  return new Intl.DateTimeFormat(currentLocale(), {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}

function Status({ state }: { state: ShipmentSummary["state"] }) {
  return (
    <Chip
      className="text-sm"
      tone={state === "dispatched" ? "success" : state === "reserved" ? "warning" : "neutral"}
    >
      {text(state)}
    </Chip>
  );
}

function DraftStock({ row }: { row: ShipmentRead["items"][number] }) {
  const query = useLotAvailability(row.lot_id);
  return (
    <ReadState pending={false} error={query.error} retry={() => void query.refetch()}>
      {query.data && <StockShortage requested={row.quantity} free={query.data.free} />}
    </ReadState>
  );
}

function RequestedLot({
  row,
  checksStock,
}: {
  row: ShipmentRead["items"][number];
  checksStock: boolean;
}) {
  const query = useLotName(row.lot_id, true);
  const lot = query.data;
  return (
    <li className="flex flex-wrap items-baseline gap-3 py-2">
      <ReadState pending={query.isPending} error={query.error} retry={() => void query.refetch()}>
        {lot && (
          <>
            <span className="min-w-0 flex-1 font-medium wrap-anywhere">{lot.reference}</span>
            <span>{text("pieceCount", { count: row.quantity })}</span>
            {lot.cost_per_unit !== null && (
              <span className="text-muted-foreground tabular-nums">
                {text("estimate", {
                  amount: formatMoney(Number(lot.cost_per_unit) * row.quantity, lot.currency),
                })}
              </span>
            )}
          </>
        )}
      </ReadState>
      {checksStock && (
        <div className="basis-full empty:hidden">
          <DraftStock row={row} />
        </div>
      )}
    </li>
  );
}

// Drafts have rates and usage only. The reservation preview owns the final rounded amounts.
function draftAmount(line: ShipmentRead["lines"][number], currency: string) {
  if (line.kind === "fixed") return formatMoney(line.amount, currency);
  const amount =
    line.kind === "unit"
      ? Number(line.quantity) * Number(line.unit_price)
      : line.kind === "duration"
        ? (Number(line.minutes) * Number(line.hourly_rate)) / 60
        : Number(line.base_amount) * Number(line.rate);
  return text("estimate", { amount: formatMoney(amount, currency) });
}

function ShipmentRevision({ value, actions }: { value: ShipmentRead; actions?: React.ReactNode }) {
  // The chip already names the state, so a change that produced it only adds its date.
  const change = operation[value.change.operation];
  return (
    <div className="grid min-w-0 gap-3">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div className="grid min-w-0 gap-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-lg font-semibold wrap-anywhere">{shipmentName(value)}</h3>
            <Status state={value.state} />
          </div>
          <p className="text-sm text-muted-foreground">
            {change !== value.state && `${text(change)} · `}
            {timestamp(value.change.created_at)}
          </p>
        </div>
        {actions}
      </header>
      {value.change.reason && (
        <p className="text-sm wrap-anywhere">
          <span className="font-medium">{text("reason")}</span> · {value.change.reason}
        </p>
      )}
      {value.receipt ? (
        <Receipt shipment={value} />
      ) : (
        <div className="grid gap-2 rounded-lg border p-4 text-sm">
          {value.state === "draft" && (
            <h4 className="font-semibold">
              {text("requested", {
                count: value.items.reduce((sum, row) => sum + row.quantity, 0),
              })}
            </h4>
          )}
          <ul className="divide-y">
            {value.items.map((row) => (
              <RequestedLot
                key={row.lot_id}
                row={row}
                checksStock={value.state === "draft" && actions !== undefined}
              />
            ))}
          </ul>
          {value.lines.length > 0 && (
            <ul className="grid gap-2 border-t pt-3">
              {value.lines.map((line, index) => (
                <li key={index} className="flex justify-between gap-4">
                  <span className="wrap-anywhere">{line.label}</span>
                  <span className="text-right tabular-nums">
                    {draftAmount(line, value.currency)}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

function History({ id }: { id: number }) {
  const query = useShipmentHistory(id);
  const [selectedVersion, setSelectedVersion] = useState<number | null>(null);
  const items = query.data?.pages.flatMap((page) => page.items) ?? [];
  const selected = items.find((item) => item.version === selectedVersion);
  return (
    <ReadState
      pending={query.isPending}
      error={query.isFetchNextPageError ? null : query.error}
      retry={() => void query.refetch()}
    >
      <div className="grid gap-1">
        {/* A revision opens below the list, never as an expanding row: the
            list stays one stable column of choices. */}
        {items.map((item) => (
          <Button
            key={item.version}
            variant="ghost"
            className={cn(
              "justify-start",
              item.version === selectedVersion && "bg-accent text-accent-foreground",
            )}
            aria-pressed={item.version === selectedVersion}
            onClick={() =>
              setSelectedVersion(item.version === selectedVersion ? null : item.version)
            }
          >
            {text(operation[item.change.operation])}
            <span className="ml-auto text-sm font-normal text-muted-foreground">
              {timestamp(item.change.created_at)}
            </span>
          </Button>
        ))}
        {selected && (
          <div className="mt-2 rounded-lg border p-4">
            <ShipmentRevision value={selected} />
          </div>
        )}
        <MorePages query={query} />
      </div>
    </ReadState>
  );
}

function Actions({
  value,
  onTask,
  disabled,
}: {
  value: ShipmentRead;
  onTask: (task: ShipmentTask) => void;
  disabled: boolean;
}) {
  const button = (
    kind: Exclude<ShipmentTask["kind"], "create">,
    variant: "default" | "outline" | "danger" = "outline",
  ) => (
    <Button
      size="sm"
      variant={variant}
      disabled={disabled}
      onClick={() => onTask({ kind, shipment: value })}
    >
      {text(kind)}
    </Button>
  );
  return (
    <div className="flex flex-wrap gap-2">
      {value.state === "draft" && (
        <>
          {button("reserve", "default")}
          {button("edit")}
          {button("cancel", "danger")}
        </>
      )}
      {value.state === "reserved" && (
        <>
          {button("dispatch", "default")}
          {button("replace")}
          {button("cancel", "danger")}
        </>
      )}
      {value.state === "dispatched" && (
        <>
          {button("return")}
          {button("credit")}
        </>
      )}
    </div>
  );
}

function Detail({
  id,
  task,
  onTask,
  onClose,
  onSaved,
}: {
  id: number;
  task: ShipmentTask | null;
  onTask: (task: ShipmentTask) => void;
  onClose: () => void;
  onSaved: (value: ShipmentRead) => void;
}) {
  const query = useShipment(id);
  const [history, setHistory] = useState(false);
  return (
    <div className="grid min-w-0 content-start gap-4">
      <ReadState pending={query.isPending} error={query.error} retry={() => void query.refetch()}>
        {query.data && (
          <>
            <ShipmentRevision
              value={query.data}
              actions={<Actions value={query.data} onTask={onTask} disabled={query.isFetching} />}
            />
            <div className="grid gap-2 border-t pt-2">
              <Button
                size="sm"
                variant="ghost"
                className="justify-self-start"
                aria-expanded={history}
                onClick={() => setHistory(!history)}
              >
                <HistoryIcon className="size-4" aria-hidden />
                {text("history")}
              </Button>
              {history && <History id={id} />}
            </div>
          </>
        )}
      </ReadState>
      {task && (
        <ShipmentFlow
          key={task.kind}
          task={task}
          current={query.data}
          onClose={onClose}
          onSaved={onSaved}
        />
      )}
    </div>
  );
}

function Workspace() {
  const access = useShipmentAccess();
  const client = useQueryClient();
  const query = useShipmentPage();
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [choice, setSelected] = useState<number | null>(null);
  const [task, setTask] = useState<ShipmentTask | null>(null);
  const [saved, setSaved] = useState(false);
  const items = query.data?.pages.flatMap((page) => page.items) ?? [];
  const term = search.trim().toLocaleLowerCase(currentLocale());
  const filtered = items.filter(
    (item) =>
      (!status || item.state === status) &&
      shipmentName(item).toLocaleLowerCase(currentLocale()).includes(term),
  );
  // Keep an open command bound to its order even when a refresh reorders the list.
  const selected =
    task && task.kind !== "create"
      ? task.shipment.id
      : (filtered.find((item) => item.id === choice)?.id ??
        (saved ? choice : filtered[0]?.id) ??
        null);
  function filter(reference: string, state: string) {
    setSearch(reference);
    setStatus(state);
    setSelected(null);
    setSaved(false);
  }
  const open = (next: ShipmentTask) => {
    setSaved(false);
    setTask(next);
  };
  const close = () => setTask(null);
  function confirm(value: ShipmentRead) {
    // A replay can legitimately return an older revision. Re-read the active
    // projections without replacing their data with the command's snapshot.
    setSearch("");
    setStatus("");
    setSelected(value.id);
    close();
    setSaved(true);
    void client.invalidateQueries({ queryKey: access.key });
  }
  return (
    <section className="grid min-w-0 gap-4">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-base font-semibold">{text("title")}</h2>
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="outline"
            loading={query.isFetching}
            onClick={() => void client.invalidateQueries({ queryKey: access.key })}
          >
            <RefreshCw aria-hidden className="size-4" />
            {text("refresh")}
          </Button>
          <Button size="sm" onClick={() => open({ kind: "create" })}>
            <Plus aria-hidden className="size-4" />
            {text("create")}
          </Button>
        </div>
      </header>
      {saved && (
        <p role="status" className="text-sm">
          {text("saved")}
        </p>
      )}
      <div
        className={
          items.length ? "grid gap-5 lg:grid-cols-[minmax(22rem,27%)_minmax(0,1fr)]" : "grid gap-4"
        }
      >
        <div className="grid min-w-0 content-start gap-3 lg:border-r lg:pr-5">
          <ReadState
            pending={query.isPending}
            error={query.isFetchNextPageError ? null : query.error}
            retry={() => void query.refetch()}
          >
            {items.length > 0 && (
              <div className="flex items-center gap-2">
                <div className="relative min-w-0 flex-1">
                  <Search
                    className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-muted-foreground"
                    size={16}
                    aria-hidden
                  />
                  <Input
                    className="pl-9"
                    aria-label={text("search")}
                    placeholder={text("search")}
                    value={search}
                    type="search"
                    onChange={(event) => filter(event.target.value, status)}
                  />
                </div>
                <select
                  className={cn(inputClasses, "w-auto max-w-1/2")}
                  aria-label={uiText("Status")}
                  value={status}
                  onChange={(event) => filter(search, event.target.value)}
                >
                  <option value="">{text("allStates")}</option>
                  {states.map((state) => (
                    <option key={state} value={state}>
                      {text(state)}
                    </option>
                  ))}
                </select>
              </div>
            )}
            {!items.length && (
              <EmptyState
                icon={Truck}
                title={text("start")}
                description={<span className="mx-auto block max-w-lg">{text("empty")}</span>}
                action={
                  <Link
                    className="text-sm font-medium text-foreground underline underline-offset-4"
                    href="/statistics?tab=costs&view=lots"
                  >
                    {uiText("costs.lots")}
                  </Link>
                }
              />
            )}
            {items.length > 0 && !filtered.length && (
              <div className="grid justify-items-start gap-3 py-3">
                <p role="status" className="text-sm text-muted-foreground">
                  {text("noMatch")}
                </p>
                <Button size="sm" variant="outline" onClick={() => filter("", "")}>
                  {uiText("Clear filters")}
                </Button>
              </div>
            )}
            {filtered.length > 0 && (
              <ul className="max-h-[55vh] divide-y divide-border overflow-y-auto">
                {filtered.map((item) => (
                  <li key={item.id} className="p-1">
                    <Button
                      size="sm"
                      variant="ghost"
                      className={`grid h-auto w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2 gap-y-1 py-2.5 text-start font-normal ${
                        selected === item.id ? "bg-accent text-accent-foreground" : ""
                      }`}
                      aria-pressed={selected === item.id}
                      onClick={() => {
                        setSelected(item.id);
                        setSaved(false);
                      }}
                    >
                      <span className="min-w-0 truncate font-medium" title={shipmentName(item)}>
                        {shipmentName(item)}
                      </span>
                      <Status state={item.state} />
                      <span className="col-span-2 text-xs text-muted-foreground">
                        {timestamp(item.dispatched_at ?? item.created_at)}
                      </span>
                    </Button>
                  </li>
                ))}
              </ul>
            )}
            <MorePages query={query} />
          </ReadState>
        </div>
        {selected !== null && (
          <Detail
            key={selected}
            id={selected}
            task={task?.kind === "create" ? null : task}
            onTask={open}
            onClose={close}
            onSaved={confirm}
          />
        )}
      </div>
      {task?.kind === "create" && <ShipmentFlow task={task} onClose={close} onSaved={confirm} />}
    </section>
  );
}

function AuthorizedPanel({ scope }: { scope: string }) {
  const client = useQueryClient();
  const [denied, setDenied] = useState(false);
  const key: readonly ["shipments", string] = ["shipments", scope];
  if (denied) return <ErrorState message={text("denied")} />;
  return (
    <ShipmentAccessContext.Provider
      value={{
        key,
        onDenied: () => {
          setDenied(true);
          client.removeQueries({ queryKey: key });
        },
      }}
    >
      <Workspace />
    </ShipmentAccessContext.Provider>
  );
}

export function ShipmentsPanel() {
  useUiLocale();
  const instance = useId();
  const { user, loading } = useAuth();
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  if (loading || !user?.is_superuser) return null;
  const scope = `${instance}:${user.id}:${session}`;
  return <AuthorizedPanel key={scope} scope={scope} />;
}
