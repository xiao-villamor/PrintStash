import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { OptionPicker } from "@/components/ui/option-picker";
import type { ShipmentDraft } from "@/lib/api/shipments";
import { currentLocale, uiText } from "@/lib/locale";
import { vaultConfigOptions } from "@/lib/queries/settings-config";
import { ExpenseLines } from "../expense-lines";
import type { useDraft } from "./draft-state";
import { shipmentText as text } from "./presentation";
import { MorePages, ReadState } from "./read-state";
import { useClosedLots, useLotAvailability, useLotName } from "./queries";
import { Stock } from "./receipt";

function SelectedLot({
  row,
  index,
  availableAgain,
  onChange,
  onRemove,
}: {
  row: ReturnType<typeof useDraft>["rows"][number];
  index: number;
  availableAgain: number;
  onChange: (quantity: string) => void;
  onRemove: () => void;
}) {
  const query = useLotAvailability(row.lotId);
  const title = useLotName(row.lotId, !row.label);
  const label = row.label ?? title.data?.reference ?? text("lotFallback", { number: index + 1 });
  return (
    <li className="grid gap-2 rounded-md border border-border p-3">
      <div className="flex flex-wrap items-end gap-2">
        <label className="grid grow gap-1 text-sm">
          {text("quantity", { lot: label })}
          <Input
            type="number"
            min={1}
            max={Number.MAX_SAFE_INTEGER}
            step={1}
            required
            value={row.quantity}
            onChange={(event) => onChange(event.target.value)}
          />
        </label>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          aria-label={uiText("Remove") + " " + label}
          onClick={onRemove}
        >
          {uiText("Remove")}
        </Button>
      </div>
      <ReadState pending={query.isPending} error={query.error} retry={() => void query.refetch()}>
        {query.data && <Stock lot={query.data} />}
        {query.data && availableAgain > 0 && (
          <span className="text-sm">
            {text("kept", { count: query.data.free + availableAgain })}
          </span>
        )}
      </ReadState>
    </li>
  );
}

function CandidateStock({ id, onAdd }: { id: number; onAdd: () => void }) {
  const query = useLotAvailability(id);
  return (
    <ReadState pending={query.isPending} error={query.error} retry={() => void query.refetch()}>
      {query.data && (
        <div className="flex flex-wrap items-center gap-2">
          <Stock lot={query.data} />
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={query.isFetching || query.data.free < 1}
            onClick={onAdd}
          >
            {text("addLot")}
          </Button>
        </div>
      )}
    </ReadState>
  );
}

export function DraftFields({
  draft,
  reserved,
  disabled,
}: {
  draft: ReturnType<typeof useDraft>;
  reserved: ShipmentDraft["items"];
  disabled: boolean;
}) {
  const query = useClosedLots();
  const config = useQuery(vaultConfigOptions());
  // The first lot sets the shipment currency. Before that, show the workspace
  // currency so packaging and postage read in the expected unit.
  const currency = draft.currency || config.data?.currency || "";
  const [candidate, setCandidate] = useState<number | null>(null);
  const availableLots =
    query.data?.pages
      .flatMap((page) => page.items)
      .filter(
        (lot) =>
          lot.state === "closed" &&
          lot.accepted_units > 0 &&
          (!draft.currency || lot.currency === draft.currency) &&
          !draft.rows.some((row) => row.lotId === lot.id),
      ) ?? [];
  const selected = availableLots.find((lot) => lot.id === candidate);
  return (
    <div className="grid gap-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="grid gap-1 text-sm">
          {text("reference")}
          <Input
            value={draft.reference}
            maxLength={200}
            onChange={(event) => draft.setReference(event.target.value)}
          />
        </label>
        <label className="grid gap-1 text-sm">
          {text("currency")}
          <Input value={currency} readOnly />
        </label>
      </div>
      <fieldset className="grid min-w-0 gap-2">
        <legend className="mb-2 text-sm font-medium">{text("lots")}</legend>
        <ul className="grid gap-2">
          {draft.rows.map((row, index) => (
            <SelectedLot
              key={row.lotId}
              row={row}
              index={index}
              availableAgain={reserved.find((item) => item.lot_id === row.lotId)?.quantity ?? 0}
              onChange={(quantity) =>
                draft.setRows(
                  draft.rows.map((item) => (item === row ? { ...row, quantity } : item)),
                )
              }
              onRemove={() => {
                const remaining = draft.rows.filter((item) => item !== row);
                draft.setRows(remaining);
                if (!remaining.length) draft.setCurrency("");
              }}
            />
          ))}
        </ul>
        <ReadState
          pending={query.isPending}
          error={query.isFetchNextPageError ? null : query.error}
          retry={() => void query.refetch()}
        >
          {availableLots.length ? (
            <OptionPicker
              label={text("pickLot")}
              disabled={disabled}
              options={availableLots.map((lot) => ({
                value: lot.id,
                label: lot.reference,
                description: `${lot.available_units === null ? "" : text("stockFree", { free: lot.available_units, accepted: lot.accepted_units }) + " · "}${lot.currency} · ${new Intl.DateTimeFormat(currentLocale(), { dateStyle: "medium" }).format(new Date(lot.created_at))}`,
              }))}
              value={selected?.id ?? null}
              onChange={setCandidate}
            />
          ) : (
            <p className="text-sm text-muted-foreground">{text("noLots")}</p>
          )}
          <MorePages query={query} />
          {selected && (
            <CandidateStock
              key={selected.id}
              id={selected.id}
              onAdd={() => {
                draft.setRows([
                  ...draft.rows,
                  { lotId: selected.id, quantity: "1", label: selected.reference },
                ]);
                draft.setCurrency(selected.currency);
                setCandidate(null);
              }}
            />
          )}
        </ReadState>
      </fieldset>
      {draft.rows.length > 0 &&
        draft.value.items.every(
          (row) => Number.isSafeInteger(row.quantity) && row.quantity > 0,
        ) && (
          <p role="status" className="text-sm font-medium">
            {text("pieceCount", {
              count: draft.value.items.reduce((sum, row) => sum + row.quantity, 0),
            })}
          </p>
        )}
      <p className="text-sm text-muted-foreground">{text("once")}</p>
      <ExpenseLines
        scope="shipment"
        currency={currency}
        value={draft.lines}
        onChange={draft.setLines}
      />
    </div>
  );
}
