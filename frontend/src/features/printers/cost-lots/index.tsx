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
import { getSessionVersion } from "@/lib/session-transport";
import { exactMoneyTitle, formatMoney } from "@/lib/currency";
import { date, quantity } from "./format";
import { Loading, ReadFailure } from "./presentation";
import { clearLotReads, useCostLots, type LotAccess } from "./queries";
import { lotText } from "./text";
import { LotWorkspace } from "./workspace";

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
  return (
    <div className="grid gap-3">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-semibold">{lotText("title")}</h2>
        {!empty && (
          <Button size="sm" onClick={() => onSelect("new")}>
            <Plus className="size-4" aria-hidden />
            {lotText("newLot")}
          </Button>
        )}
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
      {items.length > 0 && (
        <ul className="divide-y divide-border border-t">
          {items.map((lot) => (
            <li key={lot.id}>
              <Button
                variant="ghost"
                size="sm"
                className="grid h-auto w-full grid-cols-2 items-center gap-3 py-3 text-start whitespace-normal md:grid-cols-[2fr_1fr_1fr_1fr_1fr]"
                onClick={() => onSelect(lot.id)}
              >
                <span className="min-w-0 break-words">{lot.reference}</span>
                <span>
                  <Chip tone={lot.state === "closed" ? "success" : "neutral"}>
                    {lotText(lot.state)}
                  </Chip>
                </span>
                <span className="font-normal text-muted-foreground">
                  {date(lot.closed_at ?? lot.created_at)}
                </span>
                {lot.state === "closed" && (
                  <>
                    <span className="text-right tabular-nums">
                      {lotText("acceptedCount", { count: quantity(lot.accepted_units) })}
                    </span>
                    <span
                      className="text-right tabular-nums"
                      title={exactMoneyTitle(lot.total, lot.currency)}
                    >
                      {formatMoney(lot.total, lot.currency)}
                    </span>
                  </>
                )}
              </Button>
            </li>
          ))}
        </ul>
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
  const [selected, setSelected] = useState<number | "new" | null>(null);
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
    <section className="grid gap-4 rounded-lg border border-border bg-card p-4 text-card-foreground">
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
