import type {
  LotAvailability,
  PostedAllocation,
  ShipmentAllocation,
  ShipmentPreview,
  ShipmentRange,
  ShipmentRead,
} from "@/lib/api/shipments";
import { creditLineName, lotName, ordinalLabel, shipmentText as text } from "./presentation";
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

/** Each lot's share of one cost line, summed in exact minor units. */
function PostedShares({
  allocation,
  posted,
}: {
  allocation: ShipmentAllocation;
  posted: PostedAllocation;
}) {
  const lots = new Map<number, { pieces: number; minor: bigint }>();
  for (const range of posted.positions) {
    const share = lots.get(range.lot_id) ?? { pieces: 0, minor: 0n };
    const pieces = range.end - range.start;
    share.pieces += pieces;
    share.minor += BigInt(range.minor_units_per_position) * BigInt(pieces);
    lots.set(range.lot_id, share);
  }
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
  return (
    <div className="grid gap-3 text-sm">
      <p className="flex flex-wrap justify-between gap-2 font-semibold">
        <span>{text("total")}</span>
        <span className="tabular-nums">{postedMoney(value.total_minor_units, value)}</span>
      </p>
      <dl className="divide-y divide-border">
        <div className="py-2">
          <dt className="font-medium">{text("manufacturing")}</dt>
          <dd className="tabular-nums">
            {postedMoney(value.manufacturing.minor_units, value)}
            <PostedShares allocation={value} posted={value.manufacturing} />
          </dd>
        </div>
        {value.lines.map(({ line_id, line, amount, rounding_adjustment, allocation }) => (
          <div className="py-2" key={line_id}>
            <dt className="font-medium wrap-anywhere">{line.label}</dt>
            <dd className="tabular-nums">
              {postedMoney(allocation.minor_units, value)}
              {!/^-?0(?:\.0+)?$/.test(rounding_adjustment) && (
                <p className="text-muted-foreground">
                  {text("roundedFrom", {
                    amount: formatMoney(amount, value.currency, { rate: true }),
                  })}
                </p>
              )}
              <PostedShares allocation={value} posted={allocation} />
            </dd>
          </div>
        ))}
      </dl>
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
