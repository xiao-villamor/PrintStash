import { useQueryClient } from "@tanstack/react-query";
import { Layers, Plus } from "lucide-react";
import { useRef, useState, useSyncExternalStore } from "react";
import { Chip } from "@/components/ui/chip";
import { EmptyState } from "@/components/ui/empty-state";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { onAuthChange } from "@/lib/auth";
import { useAuth } from "@/lib/auth-context";
import { useUiLocale } from "@/lib/i18n";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import { getSessionVersion } from "@/lib/session-transport";
import type { CostLotSummary } from "@/lib/api/cost-lots";
import { cn } from "@/lib/utils";
import { MeasureBar } from "@/components/statistics/measure-bar";
import { reportText } from "../cost-reports/text";
import { date } from "./format";
import { Loading, ReadFailure, Money } from "./presentation";
import { clearLotReads, useCostLots, type LotAccess } from "./queries";
import { lotText } from "./text";
import { LotWorkspace } from "./workspace";

const head = " whitespace-nowrap px-3 py-2 text-right font-medium";
const figure = " whitespace-nowrap px-3 py-2.5 text-right font-mono tabular-nums";

/** Why a lot has no cost per piece yet, in the words of what to do about it. */
function pendingCost(lot: CostLotSummary) {
  if (lot.state === "draft") return lotText("draftRow");
  if (lot.state === "archived") return lotText("archivedRow");
  return lotText("noAccepted");
}

/** A closed lot without a cost per piece accepted nothing: the whole lot is a loss. */
function isLoss(lot: CostLotSummary) {
  return lot.state === "closed" && lot.cost_per_unit === null;
}

/**
 * One lot as a row: the pieces it accepted, what each cost and how many are
 * still free to ship. A lot without those figures says why instead.
 */
function LotRow({ lot, onSelect }: { lot: CostLotSummary; onSelect: () => void }) {
  const priced = lot.state === "closed" && lot.cost_per_unit !== null;
  return (
    <tr
      className={cn(
        "cursor-pointer border-t hover:bg-muted/50",
        lot.state === "archived" && "text-muted-foreground",
      )}
      onClick={onSelect}
    >
      <th scope="row" className="max-w-0 min-w-48 py-1.5 pr-3 pl-2 text-left font-normal">
        <div className="flex min-w-0 items-center gap-2">
          <Button
            variant="ghost"
            size="sm"
            className="h-auto min-w-0 justify-start px-2 py-1 font-medium"
            onClick={(event) => {
              event.stopPropagation();
              onSelect();
            }}
          >
            <span className="truncate">{lot.reference}</span>
          </Button>
          {/* Closed is the usual state, so only a draft, an archive or a loss is marked. */}
          {isLoss(lot) ? (
            <Chip tone="destructive">{lotText("lossTag")}</Chip>
          ) : (
            lot.state !== "closed" && <Chip tone="neutral">{lotText(lot.state)}</Chip>
          )}
        </div>
      </th>
      {priced ? (
        <>
          <td className={figure}>{reportText("piecesCount", { count: lot.accepted_units })}</td>
          <td className={cn(figure, "font-semibold")}>
            <Money value={lot.cost_per_unit} currency={lot.currency} />
          </td>
          <td className={figure}>
            {lot.available_units === null ? (
              lotText("unavailable")
            ) : (
              <span className="flex items-center justify-end gap-3">
                <MeasureBar className="w-24" fraction={lot.available_units / lot.accepted_units} />
                <span className="min-w-20">
                  {reportText("piecesCount", { count: lot.available_units })}
                </span>
              </span>
            )}
          </td>
        </>
      ) : (
        <>
          {isLoss(lot) && (
            <td className={figure}>{reportText("piecesCount", { count: lot.accepted_units })}</td>
          )}
          <td
            colSpan={isLoss(lot) ? 2 : 3}
            className="px-3 py-2.5 text-left text-sm text-muted-foreground"
          >
            {pendingCost(lot)}
          </td>
        </>
      )}
      <td className={figure}>
        {lot.total !== null && <Money value={lot.total} currency={lot.currency} />}
      </td>
      <td className="w-0 px-3 py-2.5 pr-4 text-right whitespace-nowrap text-muted-foreground">
        {date(lot.closed_at ?? lot.created_at)}
      </td>
    </tr>
  );
}

function LotsList({
  access,
  onSelect,
}: {
  access: LotAccess;
  onSelect: (id: number | "new") => void;
}) {
  const query = useCostLots(access);
  const items = query.data?.pages.flatMap((page) => page.items) ?? [];
  const empty = query.isSuccess && items.length === 0;
  // Archived lots hold no cost; they stay one click away instead of in the way.
  const [showArchived, setShowArchived] = useState(false);
  const archived = items.filter((lot) => lot.state === "archived").length;
  const shown = showArchived ? items : items.filter((lot) => lot.state !== "archived");
  return (
    <div className="grid gap-3">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-semibold">{lotText("title")}</h2>
        <div className="flex flex-wrap items-center gap-2">
          {archived > 0 && (
            <Button
              size="sm"
              variant="ghost"
              aria-pressed={showArchived}
              onClick={() => setShowArchived((value) => !value)}
            >
              {showArchived
                ? lotText("hideArchived")
                : lotText("showArchived", { count: archived })}
            </Button>
          )}
          {!empty && (
            <Button size="sm" onClick={() => onSelect("new")}>
              <Plus className="size-4" aria-hidden />
              {lotText("newLot")}
            </Button>
          )}
        </div>
      </header>

      {query.isPending && <Loading />}
      {query.error && (
        <ReadFailure
          message="listFailed"
          retry={() => void (query.isFetchNextPageError ? query.fetchNextPage() : query.refetch())}
          busy={query.isFetching}
        />
      )}
      {empty && (
        <EmptyState
          icon={Layers}
          action={
            <Button onClick={() => onSelect("new")}>
              <Plus className="size-4" aria-hidden />
              {lotText("newLot")}
            </Button>
          }
          title={lotText("start")}
          description={<span className="mx-auto block max-w-lg">{lotText("empty")}</span>}
        />
      )}
      {items.length > 0 && shown.length === 0 && (
        <p className="text-sm text-muted-foreground">{lotText("allArchived")}</p>
      )}
      {shown.length > 0 && (
        <div className="overflow-x-auto rounded-lg border">
          <table className="w-full text-sm">
            <thead className="bg-muted/30 text-xs text-muted-foreground">
              <tr>
                <th scope="col" className={cn(head, "w-1/3 pl-4 text-left")}>
                  {lotText("colLot")}
                </th>
                <th scope="col" className={head}>
                  {lotText("colAccepted")}
                </th>
                <th scope="col" className={head}>
                  {lotText("colPerPiece")}
                </th>
                <th scope="col" className={head}>
                  {lotText("colReady")}
                </th>
                <th scope="col" className={head}>
                  {lotText("colTotal")}
                </th>
                <th scope="col" className={cn(head, "pr-4")}>
                  {lotText("colDate")}
                </th>
              </tr>
            </thead>
            <tbody>
              {shown.map((lot) => (
                <LotRow key={lot.id} lot={lot} onSelect={() => onSelect(lot.id)} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {query.hasNextPage && (
        <Button
          className="justify-self-start"
          size="sm"
          variant="outline"
          disabled={query.isFetching}
          onClick={() => void query.fetchNextPage()}
        >
          {lotText("loadMoreLots")}
        </Button>
      )}
    </div>
  );
}

function AdminCostLots({ scope, session }: { scope: string; session: number }) {
  const client = useQueryClient();
  const params = useSearchParams();
  const router = useRouter();
  const path = usePathname();
  // The open lot lives in the URL, so a report row or a shared link can open it
  // and Back returns to the list.
  const raw = params.get("lot");
  const selected: number | "new" | null =
    raw === "new" ? "new" : raw !== null && /^\d+$/.test(raw) ? Number(raw) : null;
  const setSelected = (next: number | "new" | null) => {
    const search = new URLSearchParams(params);
    if (next === null) search.delete("lot");
    else search.set("lot", String(next));
    router.replace(`${path}?${search}`, { resetScroll: false });
  };
  const [denied, setDenied] = useState(false);
  const revoked = useRef(false);

  const access: LotAccess = {
    scope,
    active: () => !revoked.current && getSessionVersion() === session,
    onDenied: () => {
      if (revoked.current) return;
      revoked.current = true;
      clearLotReads(client, scope);
      setSelected(null);
      setDenied(true);
    },
  };

  return (
    <section className="grid gap-4">
      {denied ? (
        <ErrorState message={lotText("accessDenied")} />
      ) : (
        <>
          <div hidden={selected !== null}>
            <LotsList access={access} onSelect={setSelected} />
          </div>
          {selected !== null && (
            <LotWorkspace
              key={selected}
              id={selected === "new" ? null : selected}
              access={access}
              onBack={() => setSelected(null)}
              onCreated={setSelected}
            />
          )}
        </>
      )}
    </section>
  );
}

export function CostLotsPanel() {
  useUiLocale();
  const { user, loading } = useAuth();
  const version = useSyncExternalStore(onAuthChange, getSessionVersion, () => 0);
  if (loading || !user?.is_superuser) return null;
  const scope = `${user.id}:${version}`;
  return <AdminCostLots key={scope} scope={scope} session={version} />;
}
