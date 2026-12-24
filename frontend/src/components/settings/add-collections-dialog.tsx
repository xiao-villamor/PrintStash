import type { UseInfiniteQueryResult, InfiniteData } from "@tanstack/react-query";
import { Folder, Search } from "lucide-react";
import { useEffect, useState } from "react";
import { collectionLevels, collectionRoleName } from "@/components/settings/access-levels";
import { AccessMenu } from "@/components/settings/access-menu";
import { useAccessChange } from "@/components/settings/use-access-change";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ErrorState } from "@/components/ui/error-state";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { Switch } from "@/components/ui/switch";
import { userMessage } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { useCollectionSearch } from "@/lib/queries";
import { cn } from "@/lib/utils";
import type { CollectionGrantPage, CollectionRole, UserRead } from "@/types";

const SEARCH_DELAY = 200;

function ChoiceRow({
  label,
  name,
  meta,
  checked,
  disabled = false,
  onChange,
}: {
  label: string;
  name: string;
  meta?: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
}) {
  const parents = label.endsWith(name) ? label.slice(0, -name.length) : "";
  return (
    <label
      className={cn(
        "flex min-h-10.5 items-center gap-3 px-6 py-2 text-sm",
        disabled ? "cursor-disabled opacity-55" : "cursor-action hover:bg-popover-hover",
      )}
    >
      <Checkbox checked={checked} onChange={onChange} disabled={disabled} ariaLabel={label} />
      <Folder className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      <span className="min-w-0 flex-1 font-medium wrap-anywhere">
        {parents && (
          <span className="font-normal text-muted-foreground">
            {parents.replaceAll("/", " / ")}
          </span>
        )}
        {name}
      </span>
      {meta && <span className="shrink-0 text-field text-muted-foreground">{meta}</span>}
    </label>
  );
}

function SharedAccess({
  role,
  onRole,
  includeDescendants,
  onIncludeDescendants,
}: {
  role: CollectionRole;
  onRole: (role: CollectionRole) => void;
  includeDescendants: boolean;
  onIncludeDescendants: ((include: boolean) => void) | null;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border px-6 py-3.5 text-sm">
      <span className="flex items-center gap-2.5">
        {uiText("They can")}
        <AccessMenu
          label={uiText("Access")}
          value={role}
          levels={collectionLevels()}
          onChange={onRole}
        />
      </span>
      <span className="flex items-center gap-2.5">
        <span aria-hidden>{uiText("Include subcollections")}</span>
        <Switch
          checked={includeDescendants}
          onChange={(include) => onIncludeDescendants?.(include)}
          label={uiText("Include subcollections")}
          disabled={onIncludeDescendants === null}
        />
      </span>
    </div>
  );
}

/** Gives one person the same access to several collections in one step. */
export function AddCollectionsDialog({
  person,
  grants,
  onClose,
}: {
  person: UserRead;
  grants: UseInfiniteQueryResult<InfiniteData<CollectionGrantPage>>;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const access = useAccessChange(person.id);
  const [query, setQuery] = useState("");
  const [searched, setSearched] = useState("");
  const [chosen, setChosen] = useState<readonly number[]>([]);
  const [every, setEvery] = useState(false);
  const [role, setRole] = useState<CollectionRole>("view");
  const [includeDescendants, setIncludeDescendants] = useState(true);
  useEffect(() => {
    const timer = setTimeout(() => setSearched(query.trim()), SEARCH_DELAY);
    return () => clearTimeout(timer);
  }, [query]);
  const { hasNextPage, isFetchingNextPage, isError, fetchNextPage } = grants;
  useEffect(() => {
    if (hasNextPage && !isFetchingNextPage && !isError) void fetchNextPage();
  }, [hasNextPage, isFetchingNextPage, isError, fetchNextPage]);

  const results = useCollectionSearch(searched, "view");
  const options = results.data?.pages.flatMap((page) => page.items) ?? [];
  const held = new Map(
    grants.data?.pages.flatMap((page) => page.items).map((row) => [row.collection_id, row.role]),
  );
  const ready = grants.isSuccess && !hasNextPage;

  async function add() {
    const added = await access.apply(
      every
        ? { kind: "add-every-collection", role }
        : { kind: "add-collections", collectionIds: [...chosen], role, includeDescendants },
    );
    if (added) onClose();
  }

  return (
    <Modal
      open
      onClose={() => {
        if (!access.busy) onClose();
      }}
      title={t("access.addCollectionsFor", { name: person.username })}
      description={uiText(
        "Pick as many as you need. They all get the same access; you can change each one later.",
      )}
      className="settings-dialog sm:max-w-140"
      bodyClassName="flex flex-col p-0"
      footer={
        <>
          <Button variant="outline" onClick={onClose} disabled={access.busy}>
            {uiText("Cancel")}
          </Button>
          <Button
            onClick={() => void add()}
            loading={access.busy}
            disabled={!ready || (!every && chosen.length === 0)}
          >
            {every
              ? uiText("Add all collections")
              : chosen.length === 0
                ? uiText("Add collections")
                : t("access.addCollections", { count: chosen.length })}
          </Button>
        </>
      }
    >
      <div className="relative px-6 pb-3 pt-4">
        <Search
          className="pointer-events-none absolute left-9 top-6.5 size-4 text-muted-foreground"
          aria-hidden
        />
        <Input
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder={uiText("Search collections")}
          aria-label={uiText("Search collections")}
          className="pl-9"
        />
      </div>
      <div className="max-h-90 min-h-40 overflow-y-auto pb-2">
        {searched === "" && (
          <div className="mb-1 border-b border-border pb-1">
            <ChoiceRow
              label={uiText("All collections")}
              name={uiText("All collections")}
              checked={every}
              onChange={setEvery}
            />
            {every && (
              <p className="px-6 pb-2 text-field text-muted-foreground">
                {uiText(
                  "Every top-level collection and what is inside it. Access already given on a top-level collection changes to this one.",
                )}
              </p>
            )}
          </div>
        )}
        {results.isError ? (
          <ErrorState
            layout="inline"
            className="mx-6 my-2"
            message={userMessage(results.error)}
            onRetry={() => void results.refetch()}
            retrying={results.isFetching}
          />
        ) : results.isPending ? (
          <p role="status" className="px-6 py-3 text-sm text-muted-foreground">
            {uiText("Loading…")}
          </p>
        ) : options.length === 0 ? (
          <p className="px-6 py-3 text-sm text-muted-foreground">
            {uiText("No collections found.")}
          </p>
        ) : (
          options.map((collection) => {
            const current = held.get(collection.id);
            return (
              <ChoiceRow
                key={collection.id}
                label={collection.display_path}
                name={collection.name}
                meta={
                  current
                    ? t("access.alreadyHas", { role: collectionRoleName(current) })
                    : t("access.models", { count: collection.model_count })
                }
                checked={every || current !== undefined || chosen.includes(collection.id)}
                disabled={every || current !== undefined || access.busy}
                onChange={(checked) =>
                  setChosen((ids) =>
                    checked ? [...ids, collection.id] : ids.filter((id) => id !== collection.id),
                  )
                }
              />
            );
          })
        )}
        {results.hasNextPage && (
          <div className="px-6 py-2">
            <Button
              variant="outline"
              size="sm"
              loading={results.isFetchingNextPage}
              onClick={() => void results.fetchNextPage()}
            >
              {uiText("Show more")}
            </Button>
          </div>
        )}
      </div>
      <SharedAccess
        role={role}
        onRole={setRole}
        includeDescendants={every || includeDescendants}
        onIncludeDescendants={every ? null : setIncludeDescendants}
      />
    </Modal>
  );
}
