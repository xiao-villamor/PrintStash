import { useState } from "react";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ArrowLeft, ArrowLeftRight, History as HistoryIcon } from "lucide-react";
import { ReadFailure } from "@/components/read-failure";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { inputClasses } from "@/components/ui/input";
import { ApiError, userMessage } from "@/lib/errors";
import { formatMoney } from "@/lib/currency";
import { formatDuration, formatGrams, parseApiInstant } from "@/lib/format";
import { cn } from "@/lib/utils";
import { currentLocale, uiText } from "@/lib/locale";
import type { FileRead, ModelRead } from "@/types";
import type { SliceHistoryEntry, SliceStatus } from "@/types/slicing";
import { comparisonOptions, historyOptions, previewable } from "./queries";
import { Differences } from "./comparison";
import { ComparisonLink } from "./comparison-link";
import { printRecipe } from "./recipe";
import type { SliceText } from "./text";

interface Props {
  text: SliceText;
  model: ModelRead;
  current: SliceStatus | null;
  openSlice: (file: FileRead, id: string) => void;
  disabled: boolean;
}

function createdAt(item: SliceHistoryEntry) {
  return parseApiInstant(item.created_at)?.toLocaleString(currentLocale(), {
    dateStyle: "short",
    timeStyle: "medium",
  });
}

function recipe(item: SliceHistoryEntry, text: SliceText) {
  const summary = printRecipe(item.settings, text);
  if (item.plate_count === 1 && item.plate_number === 1) return summary;
  return [text("plateNumber", { number: item.plate_number }), summary].join(" · ");
}

function HistoryRow({
  item,
  text,
  disabled,
  openSlice,
  model,
  current,
}: Props & { item: SliceHistoryEntry }) {
  const file = model.files.find(
    (file) => file.id === item.source_file_id && file.design_version_id === item.design_version_id,
  );
  const label = model.files.find((file) => file.id === item.revision_file_id)?.revision_label;
  const { result } = item;
  const description = recipe(item, text);
  const caption = [createdAt(item), file?.original_filename ?? text("missingSource")].join(" · ");
  return (
    <li
      className="flex min-w-0 items-center gap-4 py-3 text-sm"
      aria-current={current?.id === item.id ? "true" : undefined}
    >
      <div id={`slice-info-${item.id}`} className="min-w-0 flex-1 space-y-0.5">
        <p className="truncate font-medium" title={label || description}>
          {label || description}
        </p>
        {label && (
          <p className="truncate text-sm" title={description}>
            {description}
          </p>
        )}
        <p className="truncate text-xs text-muted-foreground" title={caption}>
          {caption}
        </p>
      </div>
      <div className="shrink-0 space-y-0.5 text-end">
        {result && (
          <p className="flex justify-end gap-3 tabular-nums">
            <span>{formatDuration(result.seconds)}</span>
            <span>{formatGrams(result.grams)}</span>
            {result.cost.total !== null && (
              <span>{formatMoney(result.cost.total, result.cost.currency)}</span>
            )}
          </p>
        )}
        <p className="text-xs text-muted-foreground">
          {item.material} · {text(item.stage)}
        </p>
      </div>
      <Button
        size="sm"
        variant="outline"
        aria-describedby={`slice-info-${item.id}`}
        disabled={disabled || !file}
        onClick={() => {
          if (file) openSlice(file, item.id);
        }}
      >
        {text("open")}
      </Button>
    </li>
  );
}

type Side = "left" | "right";

function Compare({
  text,
  results,
  initial,
  model,
}: {
  model: ModelRead;
  text: SliceText;
  results: SliceHistoryEntry[];
  initial: string;
}) {
  const [left, setLeft] = useState(results.find((item) => item.id !== initial)?.id ?? "");
  const [right, setRight] = useState(initial);
  const [linked, setLinked] = useState<SliceHistoryEntry[]>([]);
  const [editing, setEditing] = useState<Side | null>(left ? null : "left");
  const [focus, setFocus] = useState<Side | null>(null);
  const choices = [
    ...results,
    ...linked.filter((item) => !results.some((result) => result.id === item.id)),
  ];
  const has = (id: string) => choices.some((item) => item.id === id);
  const available = has(left) && has(right) && left !== right;
  const query = useQuery({ ...comparisonOptions(left, right), enabled: !editing && available });

  function picker(side: Side) {
    const first = side === "left";
    const [value, other, set] = first
      ? ([left, right, setLeft] as const)
      : ([right, left, setRight] as const);
    const label = text(first ? "before" : "after");
    function close() {
      setFocus(side);
      setEditing(null);
    }
    if (editing === side)
      return (
        <ComparisonLink
          text={text}
          label={label}
          other={other}
          cancel={value ? close : undefined}
          accept={(status) => {
            if (!has(status.id)) setLinked([...linked, historyEntry(status)]);
            set(status.id);
            close();
          }}
        />
      );
    return (
      <label className="field-label block min-w-0 space-y-1">
        <span className="text-sm text-muted-foreground">{label}</span>
        <select
          className={cn(inputClasses, "truncate")}
          value={value}
          autoFocus={focus === side}
          disabled={editing !== null}
          onChange={(event) => {
            if (event.target.value) set(event.target.value);
            else setEditing(side);
          }}
        >
          {!has(value) && (
            <option value={value} disabled>
              {text("missingSource")}
            </option>
          )}
          {choices.map((item) => (
            <option disabled={item.id === other} value={item.id} key={item.id}>
              {item.model_id !== model.id
                ? text("linkedModel", { number: item.model_id }) + " · "
                : ""}
              {recipe(item, text)} · {createdAt(item)}
            </option>
          ))}
          <option value="">{text("previewLinkChoice")}</option>
        </select>
      </label>
    );
  }
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] items-start gap-2">
        {picker("left")}
        <Button
          className="mt-6"
          size="icon-sm"
          variant="outline"
          aria-label={text("swap")}
          title={text("swap")}
          disabled={Boolean(editing) || !available}
          onClick={() => {
            setLeft(right);
            setRight(left);
          }}
        >
          <ArrowLeftRight className="size-4" />
        </Button>
        {picker("right")}
      </div>
      {editing ? null : !available ? (
        <p role="alert" className="text-sm text-destructive">
          {text("linkUnavailable")}
        </p>
      ) : query.isError ? (
        <ReadFailure
          title={text("compareFailed")}
          error={query.error}
          onRetry={() => void query.refetch()}
        />
      ) : query.data ? (
        <Differences files={model.files} text={text} comparison={query.data} />
      ) : (
        <p>{uiText("Loading…")}</p>
      )}
    </div>
  );
}

function historyEntry(status: SliceStatus): SliceHistoryEntry {
  return {
    ...status,
    plate_number: status.plan.configuration.plate_number,
    plate_count: status.plan.configuration.other_plates.length + 1,
    settings: status.plan.configuration.settings,
    material: status.plan.profile.material,
  };
}

export function History(props: Props) {
  const { text, model, current } = props;
  const [mode, setMode] = useState<"closed" | "history" | "compare">("closed");
  const open = mode !== "closed";
  const query = useInfiniteQuery({ ...historyOptions(model.id), enabled: open });
  const denied = query.error instanceof ApiError && [401, 403, 404].includes(query.error.status);
  const unavailable = query.isError && (!query.isFetchNextPageError || denied);
  const history = query.data?.pages.flatMap((page) => page.items) ?? [];
  const results = history.filter(previewable);
  if (
    current &&
    current.model_id === model.id &&
    previewable(current) &&
    !history.some((item) => item.id === current.id)
  ) {
    results.unshift(historyEntry(current));
  }
  const right = results.find((item) => item.id === current?.id) ?? results[0];
  const canCompare = !unavailable && !query.isPending && results.length >= 1;
  const compare = mode === "compare" && canCompare;
  function show(file: FileRead, id: string) {
    setMode("closed");
    props.openSlice(file, id);
  }
  return (
    <>
      <Button
        size="sm"
        variant="ghost"
        disabled={props.disabled}
        onClick={() => setMode("history")}
      >
        <HistoryIcon className="size-4" />
        {text("history")}
      </Button>
      <Modal
        open={open}
        onClose={() => setMode("closed")}
        title={text(compare ? "compare" : "history")}
        className="max-w-4xl"
        headerExtra={
          canCompare && (
            <Button
              size="sm"
              variant={compare ? "ghost" : "outline"}
              onClick={() => setMode(compare ? "history" : "compare")}
            >
              {compare ? <ArrowLeft className="size-4" /> : <ArrowLeftRight className="size-4" />}
              {text(compare ? "history" : "compare")}
            </Button>
          )
        }
      >
        {unavailable ? (
          <ReadFailure
            title={text("historyFailed")}
            error={query.error}
            onRetry={() => void query.refetch()}
          />
        ) : query.isPending ? (
          <p>{uiText("Loading…")}</p>
        ) : compare && right ? (
          <Compare model={model} text={text} results={results} initial={right.id} />
        ) : !history.length && !query.hasNextPage ? (
          <p className="text-sm text-muted-foreground">{text("noResults")}</p>
        ) : (
          <>
            <ul className="divide-y">
              {history.map((item) => (
                <HistoryRow key={item.id} {...props} openSlice={show} item={item} />
              ))}
            </ul>
            {query.hasNextPage && (
              <div className="flex items-center justify-center gap-3 border-t pt-3">
                {query.isFetchNextPageError && (
                  <p role="alert" className="text-sm text-destructive">
                    {userMessage(query.error)}
                  </p>
                )}
                <Button
                  size="sm"
                  variant="outline"
                  disabled={query.isFetching}
                  loading={query.isFetchingNextPage}
                  onClick={() => void query.fetchNextPage({ cancelRefetch: false })}
                >
                  {query.isFetchNextPageError ? uiText("Retry") : text("historyOlder")}
                </Button>
              </div>
            )}
          </>
        )}
      </Modal>
    </>
  );
}
