import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  COST_LOT_ATTEMPT_LIMIT,
  COST_LOT_LINE_LIMIT,
  type CostLot,
  type CostLotCandidate,
  type CostLotDraft,
  type CostLotIntent,
} from "@/lib/api/cost-lots";
import { formatNumber } from "@/lib/format";
import { currentLocale, uiText } from "@/lib/locale";
import { vaultConfigOptions } from "@/lib/queries/settings-config";
import { ExpenseLines, type ExpenseLine } from "../expense-lines";
import { attemptFacts, finishedStates, printNames, type PrintNames } from "./format";
import { Facts, Loading, ReadFailure, RefreshButton } from "./presentation";
import { useLotBuild, useLotCandidates, type LotAccess } from "./queries";
import { lotText } from "./text";

function fields(lot?: CostLot): CostLotDraft {
  return {
    reference: lot?.reference ?? "",
    currency: lot?.currency ?? "",
    attempt_ids: lot?.attempt_ids ?? [],
    build_id: lot?.build_id ?? null,
    lot_lines: lot?.lot_lines ?? [],
    piece_lines: lot?.piece_lines ?? [],
  };
}

function changed(base: CostLotDraft, draft: CostLotDraft): Partial<CostLotDraft> {
  const differs = (left: ExpenseLine[] | number[], right: ExpenseLine[] | number[]) =>
    JSON.stringify(left) !== JSON.stringify(right);

  return {
    ...(draft.reference !== base.reference && { reference: draft.reference }),
    ...(draft.currency !== base.currency && { currency: draft.currency }),
    ...(draft.build_id !== base.build_id && { build_id: draft.build_id }),
    ...(differs(draft.attempt_ids, base.attempt_ids) && { attempt_ids: draft.attempt_ids }),
    ...(differs(draft.lot_lines, base.lot_lines) && { lot_lines: draft.lot_lines }),
    ...(differs(draft.piece_lines, base.piece_lines) && { piece_lines: draft.piece_lines }),
  };
}

/** Saved labels name the selection before its candidates page loads. */
function labelsOf(lot: CostLot | undefined): ReadonlyMap<number, PrintNames> {
  return new Map(lot?.attempt_labels.map((label) => [label.attempt_id, printNames(label)]));
}

function AttemptPicker({
  access,
  lotId,
  labels,
  ids,
  buildId,
  onSelection,
  onBuild,
  disabled,
}: {
  access: LotAccess;
  lotId: number | null;
  labels: ReadonlyMap<number, PrintNames>;
  ids: number[];
  buildId: number | null;
  onSelection: (ids: number[]) => void;
  onBuild: (id: number | null) => void;
  disabled: boolean;
}) {
  const [search, setSearch] = useState("");
  const [appliedSearch, setAppliedSearch] = useState("");
  const [known, setKnown] = useState(new Map<number, CostLotCandidate>());
  const query = useLotCandidates(access, appliedSearch, lotId);
  const build = useLotBuild(access, buildId);
  const rows = new Map(
    query.data?.pages.flatMap((page) => page.items.map((row) => [row.id, row] as const)),
  );
  const selectedIds = new Set(ids);
  const knownRow = (id: number) => rows.get(id) ?? known.get(id);
  const model = ids.map((id) => knownRow(id)?.model_id).find((value) => value !== undefined);

  function applySearch(next: string) {
    // Preserve the labels already read for this selection when its page goes away.
    setKnown(
      new Map(
        ids.flatMap((id) => {
          const row = knownRow(id);
          return row ? [[id, row] as const] : [];
        }),
      ),
    );
    setAppliedSearch(next.trim());
  }

  function choose(row: CostLotCandidate, checked: boolean) {
    if (checked) {
      setKnown((previous) => new Map(previous).set(row.id, row));
      onSelection([...ids, row.id].sort((a, b) => a - b));
    } else {
      onSelection(ids.filter((id) => id !== row.id));
    }
  }

  return (
    <fieldset className="grid min-w-0 gap-3" disabled={disabled}>
      <legend className="mb-2 text-sm font-medium">{lotText("attempts")}</legend>
      <p className="text-sm text-muted-foreground">
        {lotText(buildId === null ? "simpleHelp" : "assemblyHelp")}
      </p>
      {buildId !== null && (
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-sm font-medium">{build.data?.name ?? lotText("assembly")}</span>
          <Button type="button" size="sm" variant="ghost" onClick={() => onBuild(null)}>
            {lotText("assemblyClear")}
          </Button>
        </div>
      )}
      <div className="grid gap-4 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <div className="grid min-w-0 content-start gap-2">
          {" "}
          <div className="flex flex-wrap items-end gap-2">
            <label className="grid min-w-0 flex-1 gap-1 text-sm">
              {lotText("search")}
              <Input
                type="search"
                maxLength={128}
                value={search}
                onChange={(event) => {
                  setSearch(event.target.value);
                  if (!event.target.value) applySearch("");
                }}
                onKeyDown={(event) => {
                  if (event.key === "Enter") {
                    event.preventDefault();
                    applySearch(search);
                  }
                }}
              />
            </label>
            <Button type="button" size="sm" variant="outline" onClick={() => applySearch(search)}>
              {lotText("searchAction")}
            </Button>
          </div>
          {query.isPending && <Loading />}
          {query.error && (
            <ReadFailure
              message="candidatesFailed"
              retry={() =>
                void (query.isFetchNextPageError ? query.fetchNextPage() : query.refetch())
              }
              busy={query.isFetching}
            />
          )}
          {query.isSuccess && rows.size === 0 && (
            <p className="text-sm text-muted-foreground">{lotText("candidatesEmpty")}</p>
          )}
          {ids.length >= COST_LOT_ATTEMPT_LIMIT && (
            <p className="text-sm">{lotText("attemptLimit")}</p>
          )}
          <ul className="max-h-60 overflow-y-auto divide-y divide-border">
            {[...rows.values()].map((item) => {
              const checked = selectedIds.has(item.id);
              const productMismatch =
                buildId === null && model !== undefined && model !== item.model_id;
              const assemblyMismatch = buildId !== null && item.build_id !== buildId;
              const unavailable =
                !finishedStates.has(item.state) || productMismatch || assemblyMismatch;
              const names = printNames(item);
              const title = names.file;
              return (
                <li
                  key={item.id}
                  className="flex flex-wrap items-start gap-2 rounded-md px-2 py-2 hover:bg-muted/50 has-checked:bg-accent has-checked:text-accent-foreground"
                >
                  <label className="flex min-w-0 flex-1 items-start gap-2 text-sm">
                    <input
                      className="mt-1 size-4 shrink-0 accent-primary focus-visible:ring-ring"
                      type="checkbox"
                      checked={checked}
                      disabled={
                        disabled ||
                        (!checked && (unavailable || ids.length >= COST_LOT_ATTEMPT_LIMIT))
                      }
                      onChange={(event) => choose(item, event.target.checked)}
                      aria-label={title}
                    />
                    <span className="min-w-0 break-words">
                      <span className="block font-medium">{title}</span>
                      <span className="block text-muted-foreground">
                        {attemptFacts(item, names)}
                        {assemblyMismatch && <> · {lotText("otherAssembly")}</>}
                        {productMismatch && <> · {lotText("otherProduct")}</>}
                      </span>
                    </span>
                  </label>
                  {item.build_id !== null && item.build_id !== buildId && (
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      onClick={() => {
                        onBuild(item.build_id);
                        if (
                          finishedStates.has(item.state) &&
                          !checked &&
                          ids.length < COST_LOT_ATTEMPT_LIMIT
                        )
                          choose(item, true);
                      }}
                    >
                      {lotText("assemblySelect")}
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
          {query.hasNextPage && (
            <Button
              className="justify-self-start"
              type="button"
              size="sm"
              variant="outline"
              disabled={query.isFetching}
              onClick={() => void query.fetchNextPage()}
            >
              {lotText("loadMoreAttempts")}
            </Button>
          )}
        </div>{" "}
        <div className="grid min-w-0 content-start gap-2 rounded-md border bg-muted/30 p-3">
          <p className="text-sm font-medium" role="status">
            {lotText("selected", { count: formatNumber(ids.length) })}
          </p>
          {ids.length === 0 && (
            <p className="text-sm text-muted-foreground">{lotText("noSelection")}</p>
          )}
          <ul className="max-h-80 overflow-y-auto divide-y divide-border">
            {ids.map((id) => {
              const item = knownRow(id);
              const names = item ? printNames(item) : labels.get(id);
              const title = names?.file ?? lotText("printUnavailable");
              return (
                <li key={id} className="flex items-start justify-between gap-2 py-1">
                  <div className="min-w-0 text-sm break-words">
                    {title}
                    {item && <p className="text-muted-foreground">{attemptFacts(item, names)}</p>}
                    {!item && names && (
                      <p className="text-muted-foreground">
                        {[names.model, names.printer].filter(Boolean).join(" · ")}
                      </p>
                    )}
                  </div>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    aria-label={lotText("removeAttempt", { name: title })}
                    onClick={() => onSelection(ids.filter((other) => other !== id))}
                  >
                    {uiText("Remove")}
                  </Button>
                </li>
              );
            })}
          </ul>
        </div>
      </div>{" "}
    </fieldset>
  );
}

export function DraftFacts({ lot, buildName }: { lot: CostLot; buildName?: string }) {
  const assembly: [string, string][] =
    lot.build_id === null ? [] : [[lotText("assembly"), buildName ?? lotText("assemblyLinked")]];
  const models = [...new Set([...labelsOf(lot).values()].map((names) => names.model))];
  return (
    <Facts
      fields={[
        [lotText("reference"), lot.reference],
        [lotText("currency"), lot.currency],
        [
          lotText("attempts"),
          lot.attempt_ids.length > 0
            ? lotText("printCount", {
                count: lot.attempt_ids.length,
                models: new Intl.ListFormat(currentLocale(), { type: "conjunction" }).format(
                  models,
                ),
              })
            : lotText("noSelection"),
        ],
        ...assembly,
        ...(
          [
            [lotText("lotExpenses"), lot.lot_lines],
            [lotText("pieceExpenses"), lot.piece_lines],
          ] as const
        )
          .filter(([, lines]) => lines.length > 0)
          .map(([label, lines]): [string, string] => [
            label,
            lines.map((line) => line.label).join(" · "),
          ]),
      ]}
    />
  );
}

export function DraftEditor({
  access,
  lot,
  busy,
  saveUnavailable,
  onSave,
  onCancel,
  onReload,
  reloading,
}: {
  access: LotAccess;
  lot: CostLot | undefined;
  busy: boolean;
  saveUnavailable: boolean;
  onSave: (intent: CostLotIntent) => void;
  onCancel: (dirty: boolean) => void;
  onReload: () => void;
  reloading: boolean;
}) {
  const [base, setBase] = useState(lot);
  const [stored, setDraft] = useState(() => fields(lot));
  const [currencyEdited, setCurrencyEdited] = useState(false);
  const config = useQuery(vaultConfigOptions());
  // A new lot starts in the workspace currency until the operator types one;
  // the config can arrive after the editor opens.
  const draft =
    base || currencyEdited || stored.currency
      ? stored
      : { ...stored, currency: config.data?.currency ?? "" };
  const edits = changed(fields(base), draft);
  const dirty = Object.keys(edits).length > 0;
  const outdated = base !== undefined && lot !== undefined && base.version !== lot.version;
  const frozen = lot !== undefined && lot.state !== "draft";
  const tooManyLines =
    draft.lot_lines.length > COST_LOT_LINE_LIMIT || draft.piece_lines.length > COST_LOT_LINE_LIMIT;

  function update<K extends keyof CostLotDraft>(key: K, value: CostLotDraft[K]) {
    if (key === "currency") setCurrencyEdited(true);
    setDraft((current) => ({ ...current, currency: draft.currency, [key]: value }));
  }

  return (
    <form
      className="grid gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        if (
          busy ||
          saveUnavailable ||
          frozen ||
          outdated ||
          tooManyLines ||
          !draft.reference.trim() ||
          (!dirty && base)
        )
          return;
        const reference = draft.reference.trim();
        if (base) {
          const changes = changed(fields(base), { ...draft, reference });
          if (Object.keys(changes).length)
            onSave({ kind: "edit", id: base.id, body: { version: base.version, ...changes } });
        } else {
          onSave({ kind: "create", body: { ...draft, reference } });
        }
      }}
    >
      {outdated && lot && (
        <div className="grid justify-items-start gap-3 rounded-lg border border-border p-3">
          <p role="status" className="text-sm">
            {lotText(frozen ? "notDraft" : "staleDraft")}
          </p>
          <section className="w-full text-sm">
            <h4 className="font-medium">{lotText("currentDraft", { version: lot.version })}</h4>
            <div className="pt-2">
              <DraftFacts lot={lot} />
              {(lot.lot_lines.length > 0 || lot.piece_lines.length > 0) && (
                <fieldset className="mt-3 grid gap-3" disabled>
                  {lot.lot_lines.length > 0 && (
                    <ExpenseLines
                      currency={lot.currency}
                      scope="lot"
                      value={lot.lot_lines}
                      onChange={() => {}}
                    />
                  )}
                  {lot.piece_lines.length > 0 && (
                    <ExpenseLines
                      currency={lot.currency}
                      scope="piece"
                      value={lot.piece_lines}
                      onChange={() => {}}
                    />
                  )}
                </fieldset>
              )}
            </div>
          </section>
          {!frozen && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busy || reloading}
              onClick={() => {
                setDraft({ ...fields(lot), ...edits });
                setBase(lot);
              }}
            >
              {lotText("keepEdits", { version: lot.version })}
            </Button>
          )}
        </div>
      )}
      <fieldset className="grid min-w-0 gap-5" disabled={busy || frozen}>
        <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_10rem]">
          <label className="grid gap-1 text-sm">
            {lotText("reference")}
            <Input
              required
              maxLength={200}
              value={draft.reference}
              onChange={(event) => update("reference", event.target.value)}
            />
          </label>
          <label className="grid gap-1 text-sm">
            {lotText("currency")}
            <Input
              required
              maxLength={3}
              pattern="[A-Z]{3}"
              autoCapitalize="characters"
              placeholder={uiText("costs.currencyExample")}
              value={draft.currency}
              onChange={(event) => update("currency", event.target.value.toUpperCase())}
            />
          </label>
        </div>
        <AttemptPicker
          access={access}
          lotId={base?.id ?? null}
          labels={labelsOf(base)}
          ids={draft.attempt_ids}
          buildId={draft.build_id}
          disabled={busy || frozen}
          onSelection={(ids) => update("attempt_ids", ids)}
          onBuild={(id) => update("build_id", id)}
        />
        <div className="grid items-start gap-5 border-t pt-4 xl:grid-cols-2">
          <ExpenseLines
            currency={draft.currency}
            scope="lot"
            value={draft.lot_lines}
            onChange={(lines) => update("lot_lines", lines)}
          />
          <ExpenseLines
            currency={draft.currency}
            scope="piece"
            value={draft.piece_lines}
            onChange={(lines) => update("piece_lines", lines)}
          />
        </div>
      </fieldset>
      {tooManyLines && (
        <p role="alert" className="text-sm text-destructive">
          {lotText("lineLimit")}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        {!frozen && (
          <Button
            size="sm"
            type="submit"
            disabled={
              busy || saveUnavailable || outdated || tooManyLines || (Boolean(base) && !dirty)
            }
          >
            {lotText("save")}
          </Button>
        )}
        <Button
          size="sm"
          type="button"
          variant="ghost"
          disabled={busy}
          onClick={() => onCancel(dirty)}
        >
          {uiText("Cancel")}
        </Button>
        {base && (
          <RefreshButton disabled={busy || reloading} onClick={onReload}>
            {lotText("loadLatest")}
          </RefreshButton>
        )}
      </div>
    </form>
  );
}
