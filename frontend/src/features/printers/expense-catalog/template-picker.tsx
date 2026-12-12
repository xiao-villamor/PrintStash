import { useState } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Input, inputClasses } from "@/components/ui/input";
import { listExpenseItems, type ExpenseRevision } from "@/lib/api/expense-catalog";
import { useAuth } from "@/lib/auth-context";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import type { ExpenseLine, ExpenseScope } from "@/lib/api/attempt-receipts";
import { catalogText } from "./text";

import { expenseCatalogKey } from "./queries";

export function ExpenseTemplatePicker({
  currency,
  scope,
  onSelect,
}: {
  currency: string;
  scope: ExpenseScope;
  onSelect: (line: ExpenseLine) => void;
}) {
  return (
    <CatalogRevisionPicker
      currency={currency}
      scope={scope}
      onSelect={(revision) => onSelect(revision.line)}
    />
  );
}

/** Server-backed writes keep this revision's identity and let the server copy the line. */
export function CatalogRevisionPicker({
  currency,
  scope,
  effectiveAt,
  budget = false,
  onSelect,
}: {
  currency: string;
  scope: ExpenseScope;
  effectiveAt?: string;
  budget?: boolean;
  onSelect: (revision: ExpenseRevision) => void;
}) {
  useUiLocale();
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  if (!user?.is_superuser || !/^[A-Z]{3}$/.test(currency)) return null;

  return open ? (
    <RevisionOptions
      key={`${user.id}:${getSessionVersion()}:${currency}:${scope}:${effectiveAt}`}
      currency={currency}
      scope={scope}
      effectiveAt={effectiveAt}
      budget={budget}
      onSelect={(revision) => {
        onSelect(revision);
        setOpen(false);
      }}
      onClose={() => setOpen(false)}
    />
  ) : (
    <Button type="button" variant="outline" size="sm" onClick={() => setOpen(true)}>
      {catalogText("pickTemplate")}
    </Button>
  );
}

function RevisionOptions({
  currency,
  scope,
  effectiveAt,
  budget,
  onSelect,
  onClose,
}: {
  currency: string;
  scope: ExpenseScope;
  effectiveAt?: string;
  budget: boolean;
  onSelect: (revision: ExpenseRevision) => void;
  onClose: () => void;
}) {
  const [now, setNow] = useState(() => new Date().toISOString());
  const [search, setSearch] = useState("");
  const [choice, setChoice] = useState("");
  const at = effectiveAt ?? now;
  const query = useInfiniteQuery({
    queryKey: [
      ...expenseCatalogKey,
      "picker",
      getSessionVersion(),
      at,
      effectiveAt !== undefined,
      search.trim(),
    ],
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) =>
      listExpenseItems(
        pageParam,
        {
          at,
          q: search.trim(),
          include_archived: effectiveAt ? "true" : undefined,
        },
        signal,
      ),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  const matches = (query.data?.pages ?? []).flatMap(({ items }) =>
    items.flatMap(({ archived_at, revision }) =>
      (!archived_at || Date.parse(archived_at) > Date.parse(at)) &&
      revision.currency === currency &&
      revision.scopes.includes(scope) &&
      (!budget || (revision.line.kind !== "percentage" && revision.line.category !== "shipping"))
        ? [revision]
        : [],
    ),
  );
  const selected = matches.find(({ id }) => String(id) === choice);
  return (
    <div className="grid gap-2 rounded-md border border-border p-3">
      <label className="grid gap-1 text-sm">
        {catalogText("findTemplate")}
        <Input
          value={search}
          maxLength={200}
          onChange={(event) => {
            setChoice("");
            setSearch(event.target.value);
          }}
        />
      </label>
      {query.isPending && (
        <p role="status" className="text-sm">
          {uiText("Loading")}
        </p>
      )}
      {query.isError && (
        <ErrorState message={userMessage(query.error)} onRetry={() => void query.refetch()} />
      )}
      {query.isSuccess && (
        <>
          {matches.length ? (
            <label className="grid gap-1 text-sm">
              {catalogText("templateChoice")}
              <select
                className={inputClasses}
                value={choice}
                onChange={(event) => setChoice(event.target.value)}
              >
                <option value="">{catalogText("pickTemplate")}</option>
                {matches.map((revision) => (
                  <option key={revision.id} value={revision.id}>
                    {revision.line.label} ·{" "}
                    {catalogText("templateSource", {
                      id: revision.item_id,
                      version: revision.version,
                    })}
                  </option>
                ))}
              </select>
            </label>
          ) : (
            <p className="text-sm text-muted-foreground">{catalogText("noMatching")}</p>
          )}
          {query.hasNextPage && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={query.isFetching}
              onClick={() => void query.fetchNextPage()}
            >
              {catalogText("loadMore")}
            </Button>
          )}
        </>
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" size="sm" onClick={onClose}>
          {uiText("Cancel")}
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={query.isFetching}
          onClick={() => {
            setChoice("");
            if (effectiveAt) void query.refetch();
            else setNow(new Date().toISOString());
          }}
        >
          {catalogText("refreshTemplates")}
        </Button>
        <Button
          type="button"
          size="sm"
          disabled={!selected || !query.isSuccess || query.isFetching}
          onClick={() => {
            if (selected) onSelect(selected);
          }}
        >
          {catalogText("addTemplate")}
        </Button>
      </div>
    </div>
  );
}
