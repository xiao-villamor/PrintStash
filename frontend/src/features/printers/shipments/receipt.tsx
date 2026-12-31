import { Equal, Plus } from "lucide-react";
import type {
  LotAvailability,
  PostedAllocation,
  ShipmentAllocation,
  ShipmentPreview,
  ShipmentRange,
  ShipmentRead,
} from "@/lib/api/shipments";
import {
  creditLineName,
  exceedsStock,
  lotName,
  ordinalLabel,
  shipmentText as text,
} from "./presentation";
import { formatNumber } from "@/lib/format";
import { Reading } from "@/components/statistics/figure";
import { formatAmount, formatMinorMoney, formatMoney, minorUnitsToDecimal } from "@/lib/currency";

/** Posted minor units at the exponent the receipt was issued with. */
function postedMoney(minor: string, allocation: ShipmentAllocation) {
  return formatMinorMoney(minor, allocation.currency, allocation.currency_exponent);
}

export function Stock({ lot }: { lot: LotAvailability }) {
  return (
    <span className="text-sm text-muted-foreground">
      {[
        text("stockFree", { free: lot.free, accepted: lot.accepted }),
        ...(lot.reserved ? [text("stockReserved", { count: lot.reserved })] : []),
        ...(lot.shipped ? [text("stockShipped", { count: lot.shipped })] : []),
        ...(lot.returned_unusable ? [text("stockUnusable", { count: lot.returned_unusable })] : []),
      ].join(" · ")}
    </span>
  );
}

/** Demand a draft may keep but a reservation would refuse. */
export function StockShortage({
  id,
  requested,
  free,
  replacing = false,
}: {
  id?: string;
  requested: number;
  free: number;
  replacing?: boolean;
}) {
  if (!exceedsStock(requested, free)) return null;
  return (
    <p id={id} role="status" className="text-sm text-warning">
      {text(replacing ? "stockError" : "draftShortage")}{" "}
      {text("stockCapacity", { requested, free })}
    </p>
  );
}

function RangeList({
  positions,
  allocation,
}: {
  positions: ShipmentRange[];
  allocation: ShipmentAllocation;
}) {
  return (
    <ul className="grid gap-1">
      {positions.map((position) => (
        <li key={`${position.lot_id}:${position.start}`}>
          {lotName(allocation, position.lot_id)} · {ordinalLabel(position)}
        </li>
      ))}
    </ul>
  );
}

/** Rounding can split one lot into multiple ranges even on the same line. */
function shares(posted: PostedAllocation) {
  const lots = new Map<number, { pieces: number; minor: bigint }>();
  for (const range of posted.positions) {
    const share = lots.get(range.lot_id) ?? { pieces: 0, minor: 0n };
    const pieces = range.end - range.start;
    share.pieces += pieces;
    share.minor += BigInt(range.minor_units_per_position) * BigInt(pieces);
    lots.set(range.lot_id, share);
  }
  return lots;
}

function PostedShares({
  allocation,
  posted,
}: {
  allocation: ShipmentAllocation;
  posted: PostedAllocation;
}) {
  const lots = shares(posted);
  if (lots.size === 1) return <RangeList positions={posted.positions} allocation={allocation} />;
  return (
    <ul className="mt-1 grid gap-1 text-sm text-muted-foreground">
      {[...lots].map(([lotId, share]) => (
        <li key={lotId}>
          {text("lotShare", {
            lot: lotName(allocation, lotId),
            count: share.pieces,
            amount: postedMoney(share.minor.toString(), allocation),
          })}
        </li>
      ))}
    </ul>
  );
}

function Allocation({ value }: { value: ShipmentAllocation }) {
  const lots = shares(value.manufacturing);
  // Every charge is already distributed by the server. Keep its posted
  // shares intact, including penny differences within a single lot.
  const costs = value.lines.map((line) => ({ ...line, lots: shares(line.allocation) }));
  for (const cost of costs) {
    for (const id of cost.lots.keys()) {
      if (!lots.has(id)) throw new Error("Shipment charge outside manufacturing allocation");
    }
  }
  const pieces = value.positions.reduce((count, range) => count + range.end - range.start, 0);
  const total = BigInt(value.total_minor_units);
  const manufacturing = BigInt(value.manufacturing.minor_units);
  function money(minor: bigint) {
    return postedMoney(minor.toString(), value);
  }
  function average(minor: bigint, quantity: number) {
    const count = BigInt(quantity);
    return (minor + count / 2n) / count;
  }
  // The column heading carries the currency once for the whole ledger.
  function figure(minor: bigint) {
    return formatAmount(
      minorUnitsToDecimal(minor.toString(), value.currency_exponent),
      value.currency,
    );
  }
  const cell = "px-3 py-3 text-right whitespace-nowrap tabular-nums";
  return (
    <div className="grid min-w-0 gap-4 text-sm">
      <div className="flex flex-wrap items-center gap-x-5 gap-y-3 rounded-lg bg-muted/50 px-5 py-4">
        {costs.length > 0 && (
          <>
            <div className="grid gap-1">
              <span className="text-muted-foreground">{text("manufacturing")}</span>
              <Reading size="md" shown={money(manufacturing)} />
            </div>
            <Plus aria-hidden size={16} className="mt-6 text-muted-foreground" />
            <div className="grid gap-1">
              <span className="text-muted-foreground">{text("expenses")}</span>
              <Reading size="md" shown={money(total - manufacturing)} />
            </div>
            <Equal aria-hidden size={16} className="mt-6 text-muted-foreground" />
          </>
        )}
        <div className="grid gap-1">
          <span className="font-medium">{text("total")}</span>
          <Reading size="lg" shown={money(total)} />
        </div>
        <div className="ml-auto grid gap-1 text-right">
          <span className="font-medium">{text("pieceCount", { count: pieces })}</span>
          <span className="text-muted-foreground">
            {text("average", { amount: money(average(total, pieces)) })}
          </span>
        </div>
      </div>
      <div className="min-w-0 overflow-x-auto">
        <table className="w-full text-right">
          <caption className="sr-only">
            {text("byLot")} · {value.currency}
          </caption>
          <thead className="border-b text-muted-foreground">
            <tr className="[&>th]:px-3 [&>th]:py-2 [&>th]:font-medium">
              <th scope="col" className="min-w-40 text-left">
                {text("lot")}
              </th>
              <th scope="col">{text("pieces")}</th>
              <th scope="col">{text("manufacturing")}</th>
              {costs.map(({ line_id, line, amount, rounding_adjustment }) => (
                <th scope="col" key={line_id} className="min-w-28 max-w-56 wrap-anywhere">
                  {line.label}
                  {Number(rounding_adjustment) !== 0 && (
                    <p className="font-normal">
                      {text("roundedFrom", {
                        amount: formatMoney(amount, value.currency, { rate: true }),
                      })}
                    </p>
                  )}
                </th>
              ))}
              <th scope="col">{text("perPiece")}</th>
              <th scope="col">
                {text("lotTotal")} ({value.currency})
              </th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {[...lots].map(([id, share]) => {
              const charges = costs.map((cost) => cost.lots.get(id)?.minor ?? 0n);
              const sum = charges.reduce((subtotal, amount) => subtotal + amount, share.minor);
              return (
                <tr key={id} className="hover:bg-muted/40">
                  <th
                    scope="row"
                    className="max-w-72 px-3 py-4 text-left font-medium wrap-anywhere"
                  >
                    {lotName(value, id)}
                  </th>
                  <td className={cell}>{formatNumber(share.pieces)}</td>
                  <td className={cell}>{figure(share.minor)}</td>
                  {charges.map((charge, i) => (
                    <td key={costs[i].line_id} className={cell}>
                      {figure(charge)}
                    </td>
                  ))}
                  <td className={cell}>{figure(average(sum, share.pieces))}</td>
                  <td className={`${cell} font-semibold`}>{figure(sum)}</td>
                </tr>
              );
            })}
          </tbody>
          {lots.size > 1 && (
            <tfoot className="border-t bg-muted/30 font-semibold">
              <tr>
                <th scope="row" className="px-3 py-3 text-left">
                  {text("total")}
                </th>
                <td className={cell}>{formatNumber(pieces)}</td>
                <td className={cell}>{figure(manufacturing)}</td>
                {costs.map((cost) => (
                  <td key={cost.line_id} className={cell}>
                    {figure(BigInt(cost.allocation.minor_units))}
                  </td>
                ))}
                <td className={cell}>{figure(average(total, pieces))}</td>
                <td className={cell}>{figure(total)}</td>
              </tr>
            </tfoot>
          )}
        </table>
      </div>
    </div>
  );
}

function Adjustment({
  effect,
  allocation,
}: {
  effect: NonNullable<ShipmentRead["change"]["adjustment"]>;
  allocation: ShipmentAllocation;
}) {
  if (effect.kind === "return")
    return (
      <div className="grid gap-1 rounded-lg bg-muted/40 p-4 text-sm wrap-anywhere">
        <h4 className="font-medium">{text("returnedPieces")}</h4>
        <RangeList positions={effect.returned} allocation={allocation} />
        <h4 className="mt-2 font-medium">{text("restockedPieces")}</h4>
        {effect.restocked.length ? (
          <RangeList positions={effect.restocked} allocation={allocation} />
        ) : (
          <p>{text("noneRestocked")}</p>
        )}
      </div>
    );
  return (
    <div className="grid gap-2 rounded-lg bg-muted/40 p-4 text-sm wrap-anywhere">
      <h4 className="font-medium">{text("creditEffect")}</h4>
      <ul className="grid gap-2">
        {effect.credits.map(({ line_id, allocation: posted }, index) => (
          <li key={index}>
            {creditLineName(allocation, line_id)} · {postedMoney(posted.minor_units, allocation)}
            <PostedShares allocation={allocation} posted={posted} />
          </li>
        ))}
      </ul>
    </div>
  );
}

export function Review({
  value,
  original,
  items,
}: {
  value: ShipmentPreview;
  original?: ShipmentAllocation;
  items: ShipmentRead["items"];
}) {
  return (
    <div className="grid min-w-0 gap-3" aria-live="polite">
      {value.effect.kind === "allocation" ? (
        <Allocation value={value.effect} />
      ) : (
        original && <Adjustment effect={value.effect} allocation={original} />
      )}
      {value.effect.kind === "allocation" && value.availability.length > 0 && (
        <ul className="grid gap-2 text-sm">
          {value.availability.map((lot) => {
            if (value.effect.kind !== "allocation") return null;
            const quantity = items.find((item) => item.lot_id === lot.lot_id)?.quantity ?? 0;
            return (
              <li key={lot.lot_id} className="grid gap-1">
                <span className="font-medium">
                  {lotName(value.effect, lot.lot_id)} ·{" "}
                  {text("freeAfter", { count: lot.free - quantity })}
                </span>
                <Stock lot={lot} />
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export function Receipt({ shipment }: { shipment: ShipmentRead }) {
  const issue = shipment.receipt;
  if (!issue) return null;
  return (
    <div className="grid min-w-0 gap-3 border-t pt-4">
      <h4 className="text-base font-semibold">
        {text(shipment.state === "dispatched" ? "issued" : "allocation")}
      </h4>
      <Allocation value={issue.allocation} />
      {shipment.change.adjustment && (
        <Adjustment effect={shipment.change.adjustment} allocation={issue.allocation} />
      )}
      {shipment.credited_minor_units !== "0" && (
        <p className="text-sm font-medium">
          {text("creditedTotal", {
            amount: postedMoney(shipment.credited_minor_units, issue.allocation),
          })}
        </p>
      )}
    </div>
  );
}
