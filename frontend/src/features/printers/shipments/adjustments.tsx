import { useState, type FormEvent, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input, inputClasses } from "@/components/ui/input";
import type {
  ShipmentAllocation,
  ShipmentCorrection,
  ShipmentRange,
  ShipmentRead,
} from "@/lib/api/shipments";
import { uiText } from "@/lib/locale";
import { DecimalField } from "../expense-lines/decimal-field";
import { creditLineName, lotName, ordinalLabel, shipmentText as text } from "./presentation";
import { MorePages, ReadState } from "./read-state";
import { useShipmentHistory } from "./queries";

type RangeInput = {
  id: string;
  source: ShipmentRange;
  start: string;
  last: string;
  restock: boolean;
};
type CreditInput = { id: string; line: number; amount: string; ranges: RangeInput[] };

function availableReturns(issued: ShipmentRange[], history: ShipmentRead[]) {
  return history.reduce((remaining, revision) => {
    const effect = revision.change.adjustment;
    if (effect?.kind !== "return") return remaining;
    return effect.returned.reduce(
      (stock, cut) =>
        stock.flatMap((range) => {
          if (range.lot_id !== cut.lot_id || cut.end <= range.start || cut.start >= range.end)
            return [range];
          return [
            ...(range.start < cut.start ? [{ ...range, end: cut.start }] : []),
            ...(range.end > cut.end ? [{ ...range, start: cut.end }] : []),
          ];
        }),
      remaining,
    );
  }, issued);
}

function selectedRanges(inputs: RangeInput[], source: ShipmentRange[]) {
  const positions: ShipmentRange[] = [];
  for (const input of inputs) {
    const start = Number(input.start);
    const last = Number(input.last);
    const range = permittedRange(input, source);
    if (!range || !Number.isSafeInteger(start) || !Number.isSafeInteger(last) || last < start)
      return null;
    const position = { lot_id: range.lot_id, start, end: last + 1 };
    if (
      positions.some(
        (other) =>
          other.lot_id === position.lot_id &&
          other.start < position.end &&
          position.start < other.end,
      )
    )
      return null;
    positions.push(position);
  }
  return positions.length ? positions : null;
}

function permittedRange(row: RangeInput, source: ShipmentRange[]) {
  return source.find(
    (range) =>
      range.lot_id === row.source.lot_id &&
      Number(row.start) >= range.start &&
      Number(row.last) < range.end,
  );
}

function applySource(row: Pick<RangeInput, "id" | "restock">, range: ShipmentRange): RangeInput {
  return { ...row, source: range, start: String(range.start), last: String(range.end - 1) };
}

function RangePicker({
  value,
  onChange,
  source,
  allocation,
  physical,
}: {
  value: RangeInput[];
  onChange: (value: RangeInput[]) => void;
  source: ShipmentRange[];
  allocation: ShipmentAllocation;
  physical?: boolean;
}) {
  return (
    <div className="grid gap-2">
      {value.map((row) => {
        const current =
          source.find(
            (range) =>
              range.lot_id === row.source.lot_id &&
              range.start === row.source.start &&
              range.end === row.source.end,
          ) ?? permittedRange(row, source);
        const change = (next: RangeInput) =>
          onChange(value.map((item) => (item === row ? next : item)));
        return (
          <div key={row.id} className="grid gap-2 rounded-md border border-border p-3">
            <label className="grid gap-1 text-sm">
              {text("positionRange")}
              <select
                className={inputClasses}
                required
                value={current ? source.indexOf(current) : ""}
                onChange={(event) => change(applySource(row, source[Number(event.target.value)]))}
              >
                <option value="" disabled>
                  {uiText("Select")}
                </option>
                {source.map((range, index) => (
                  <option key={`${range.lot_id}:${range.start}`} value={index}>
                    {lotName(allocation, range.lot_id)} · {ordinalLabel(range)}
                  </option>
                ))}
              </select>
            </label>
            <div className="grid grid-cols-2 gap-2">
              <label className="grid gap-1 text-sm">
                {text("firstPiece")}
                <Input
                  type="number"
                  required
                  min={current?.start}
                  max={current ? current.end - 1 : undefined}
                  value={row.start}
                  onChange={(event) => change({ ...row, start: event.target.value })}
                />
              </label>
              <label className="grid gap-1 text-sm">
                {text("lastPiece")}
                <Input
                  type="number"
                  required
                  min={Number(row.start)}
                  max={current ? current.end - 1 : undefined}
                  value={row.last}
                  onChange={(event) => change({ ...row, last: event.target.value })}
                />
              </label>
            </div>
            {physical && (
              <div className="flex items-center gap-2 text-sm">
                <Checkbox
                  checked={row.restock}
                  ariaLabel={text("restock")}
                  onChange={(restock) => change({ ...row, restock })}
                />
                <span>{text("restock")}</span>
              </div>
            )}
            <Button
              type="button"
              size="sm"
              className="justify-self-start"
              variant="ghost"
              onClick={() => onChange(value.filter((item) => item !== row))}
            >
              {uiText("Remove")}
            </Button>
          </div>
        );
      })}
      {source.length > 0 && (
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="justify-self-start"
          onClick={() =>
            onChange([
              ...value,
              applySource({ id: crypto.randomUUID(), restock: false }, source[0]),
            ])
          }
        >
          {text("addRange")}
        </Button>
      )}
    </div>
  );
}

export function ReturnFields({
  shipment,
  allocation,
  reason,
  reasonField,
  onReview,
}: {
  shipment: ShipmentRead;
  allocation: ShipmentAllocation;
  reason: string;
  reasonField: ReactNode;
  onReview: (event: FormEvent<HTMLFormElement>, value: ShipmentCorrection | null) => void;
}) {
  const query = useShipmentHistory(shipment.id);
  const history = query.data?.pages.flatMap((page) => page.items) ?? [];
  const [ranges, setRanges] = useState<RangeInput[]>([]);
  // Bind selections to lot ordinals even when a new return splits the available ranges.
  const source = availableReturns(
    allocation.positions,
    history.filter((revision) => revision.version <= shipment.version),
  );
  return (
    <form
      className="grid gap-3"
      noValidate
      onSubmit={(event) => {
        const returned = selectedRanges(ranges, source);
        onReview(
          event,
          returned && !query.hasNextPage && !query.isFetching
            ? {
                kind: "return",
                reason,
                returned,
                restocked: returned.filter((_, index) => ranges[index].restock),
              }
            : null,
        );
      }}
    >
      {reasonField}
      <ReadState
        pending={query.isPending}
        error={query.isFetchNextPageError ? null : query.error}
        retry={() => void query.refetch()}
      >
        {query.hasNextPage ? (
          <p className="text-sm">{text("loadReturns")}</p>
        ) : source.length ? (
          <RangePicker
            value={ranges}
            onChange={setRanges}
            source={source}
            allocation={allocation}
            physical
          />
        ) : (
          <p className="text-sm">{text("noReturnable")}</p>
        )}
        <MorePages query={query} />
        {!query.hasNextPage && source.length > 0 && (
          <Button
            className="justify-self-start"
            type="submit"
            disabled={query.isFetching || !ranges.length}
          >
            {text("reviewChanges")}
          </Button>
        )}
      </ReadState>
    </form>
  );
}

export function CreditFields({
  allocation,
  reason,
  reasonField,
  onReview,
}: {
  allocation: ShipmentAllocation;
  reason: string;
  reasonField: ReactNode;
  onReview: (event: FormEvent<HTMLFormElement>, value: ShipmentCorrection | null) => void;
}) {
  const [credits, setCredits] = useState<CreditInput[]>([]);
  return (
    <form
      className="grid gap-3"
      noValidate
      onSubmit={(event) => {
        const entries: Extract<ShipmentCorrection, { kind: "credit" }>["credits"] = [];
        for (const row of credits) {
          const positions = selectedRanges(row.ranges, allocation.positions);
          if (!positions) return onReview(event, null);
          const entry: (typeof entries)[number] = { line_id: row.line, positions };
          if (row.amount) entry.amount = row.amount;
          entries.push(entry);
        }
        onReview(event, entries.length ? { kind: "credit", reason, credits: entries } : null);
      }}
    >
      {reasonField}
      {credits.map((row) => {
        const update = (next: CreditInput) =>
          setCredits(credits.map((item) => (item === row ? next : item)));
        return (
          <fieldset key={row.id} className="grid gap-2 rounded-md border border-border p-3">
            <label className="grid gap-1 text-sm">
              {text("creditLine")}
              <select
                className={inputClasses}
                value={row.line}
                onChange={(event) => update({ ...row, line: Number(event.target.value) })}
              >
                {[0, ...allocation.lines.map((line) => line.line_id)].map((line) => (
                  <option key={line} value={line}>
                    {creditLineName(allocation, line)}
                  </option>
                ))}
              </select>
            </label>
            <DecimalField
              label={text("amountOptional")}
              required={false}
              value={row.amount}
              onChange={(amount) => update({ ...row, amount })}
              pattern="(?=[0-9.]*[1-9])[0-9]{1,19}(?:[.][0-9]{1,6})?"
            />
            <p className="text-sm text-muted-foreground">{text("fullCredit")}</p>
            <RangePicker
              value={row.ranges}
              onChange={(ranges) => update({ ...row, ranges })}
              source={allocation.positions}
              allocation={allocation}
            />
            <Button
              type="button"
              size="sm"
              className="justify-self-start"
              variant="ghost"
              onClick={() => setCredits(credits.filter((item) => item !== row))}
            >
              {uiText("Remove")} · {text("creditLine")}
            </Button>
          </fieldset>
        );
      })}
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          variant="outline"
          onClick={() =>
            setCredits([...credits, { id: crypto.randomUUID(), line: 0, amount: "", ranges: [] }])
          }
        >
          {text("addCredit")}
        </Button>
        <Button type="submit" disabled={!credits.length}>
          {text("reviewChanges")}
        </Button>
      </div>
    </form>
  );
}
