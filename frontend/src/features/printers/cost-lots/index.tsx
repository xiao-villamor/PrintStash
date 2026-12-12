import { useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useRef, useState, useSyncExternalStore } from "react";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { onAuthChange } from "@/lib/auth";
import { useAuth } from "@/lib/auth-context";
import { useUiLocale } from "@/lib/i18n";
import { getSessionVersion } from "@/lib/session-transport";
import { date, money, quantity } from "./format";
import { Loading, ReadFailure } from "./presentation";
import { clearLotReads, useCostLots, type LotAccess } from "./queries";
import { lotText } from "./text";
import { LotWorkspace } from "./workspace";

function LotsList({ access, onSelect }: { access: LotAccess; onSelect: (id: number) => void }) {
  const query = useCostLots(access);
  const items = query.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <div className="grid gap-3">
      {query.isPending && <Loading />}
      {query.error && (
        <ReadFailure
          message="listFailed"
          retry={() => void (query.isFetchNextPageError ? query.fetchNextPage() : query.refetch())}
          busy={query.isFetching}
        />
      )}
      {query.isSuccess && items.length === 0 && (
        <p className="text-sm text-muted-foreground">{lotText("empty")}</p>
      )}
      {items.length > 0 && (
        <ul className="divide-y divide-border">
          {items.map((lot) => (
            <li key={lot.id}>
              <Button
                variant="ghost"
                size="sm"
                className="h-auto min-h-9 w-full flex-wrap justify-between gap-2 py-2 text-start whitespace-normal"
                onClick={() => onSelect(lot.id)}
              >
                <span className="min-w-0 break-words">{lot.reference}</span>
                <span className="text-sm font-normal text-muted-foreground">
                  {lotText(lot.state)} · {date(lot.closed_at ?? lot.created_at)}
                  {lot.state === "closed" && (
                    <>
                      {" "}
                      · {quantity(lot.accepted_units)} · {money(lot.total, lot.currency)}
                    </>
                  )}
                </span>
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
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-base font-semibold">{lotText("title")}</h2>
        {!denied && selected === null && (
          <Button size="sm" onClick={() => setSelected("new")}>
            <Plus className="size-4" aria-hidden />
            {lotText("newLot")}
          </Button>
        )}
      </header>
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
