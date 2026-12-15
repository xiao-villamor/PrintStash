import type {
  LotAvailability,
  PostedAllocation,
  ShipmentAllocation,
  ShipmentPreview,
  ShipmentRange,
  ShipmentRead,
} from "@/lib/api/shipments";
import { creditLineName, lotName, ordinalLabel, shipmentText as text } from "./presentation";
import { Reading } from "@/components/statistics/figure";
import { formatMinorMoney, formatMoney } from "@/lib/currency";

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
  if (lots.size < 2) return null;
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
  // Shipping lines reuse the same pieces. Add their cost without counting the pieces again.
  for (const { allocation } of value.lines) {
    for (const [id, share] of shares(allocation)) {
      const lot = lots.get(id);
      if (!lot) throw new Error("Shipment charge outside manufacturing allocation");
      lot.minor += share.minor;
    }
  }
  const pieces = value.positions.reduce((count, range) => count + range.end - range.start, 0);
  const count = BigInt(pieces);
  const total = BigInt(value.total_minor_units);
  const average = (total + count / 2n) / count;
  return (
    <div className="grid gap-3 text-sm">
      <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
        <span className="sr-only">{text("total")}</span>
        <Reading size="md" shown={postedMoney(value.total_minor_units, value)} />
        <span className="font-medium">{text("pieceCount", { count: pieces })}</span>
        <span className="text-muted-foreground">
          {text("average", { amount: postedMoney(average.toString(), value) })}
        </span>
      </div>
      <div className="grid gap-x-6 gap-y-3 xl:grid-cols-2">
        <section>
          <h5 className="border-b pb-2 font-medium">{text("byLot")}</h5>
          <ul className="divide-y">
            {[...lots].map(([id, share]) => (
              <li key={id} className="flex items-baseline gap-3 py-2">
                <span className="min-w-0 flex-1 wrap-anywhere">{lotName(value, id)}</span>
                <span className="text-muted-foreground">
                  {text("pieceCount", { count: share.pieces })}
                </span>
                <span className="font-mono tabular-nums">
                  {postedMoney(share.minor.toString(), value)}
                </span>
              </li>
            ))}
          </ul>
        </section>
        <section>
          <h5 className="border-b pb-2 font-medium">{text("breakdown")}</h5>
          <dl className="divide-y">
            <div className="flex justify-between gap-3 py-2">
              <dt>{text("manufacturing")}</dt>
              <dd className="font-mono tabular-nums">
                {postedMoney(value.manufacturing.minor_units, value)}
              </dd>
            </div>
            {value.lines.map(({ line_id, line, amount, rounding_adjustment, allocation }) => (
              <div className="flex justify-between gap-3 py-2" key={line_id}>
                <dt className="wrap-anywhere">
                  {line.label}
                  {Number(rounding_adjustment) !== 0 && (
                    <p className="text-xs text-muted-foreground">
                      {text("roundedFrom", {
                        amount: formatMoney(amount, value.currency, { rate: true }),
                      })}
                    </p>
                  )}
                </dt>
                <dd className="font-mono tabular-nums">
                  {postedMoney(allocation.minor_units, value)}
                </dd>
              </div>
            ))}
          </dl>
        </section>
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
      <div className="grid gap-1 text-sm">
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
    <div className="grid gap-2 text-sm">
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
    <div className="grid gap-3" aria-live="polite">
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
    <div className="grid gap-3 rounded-lg border border-border p-3">
      <h4 className="font-semibold">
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
