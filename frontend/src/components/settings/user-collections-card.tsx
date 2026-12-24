import { useInfiniteQuery } from "@tanstack/react-query";
import { Folder, Plus } from "lucide-react";
import { useState } from "react";
import { collectionLevels } from "@/components/settings/access-levels";
import { AccessMenu } from "@/components/settings/access-menu";
import { AddCollectionsDialog } from "@/components/settings/add-collections-dialog";
import { useAccessChange } from "@/components/settings/use-access-change";
import { SettingsCard, SettingsEmptyRow } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { useAuth } from "@/lib/auth-context";
import { userMessage } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { userCollectionsOptions } from "@/lib/queries/settings-access";
import type { CollectionGrantRead, UserRead } from "@/types";

function CollectionName({ row }: { row: CollectionGrantRead }) {
  const parents = row.display_path.split("/").slice(0, -1);
  return (
    <p className="text-sm font-medium">
      {parents.map((parent, depth) => (
        <span
          key={parents.slice(0, depth + 1).join("/")}
          className="font-normal text-muted-foreground"
        >
          {parent} /{" "}
        </span>
      ))}
      {row.name}
    </p>
  );
}

function CollectionRow({ userId, row }: { userId: number; row: CollectionGrantRead }) {
  const { t } = useI18n();
  const access = useAccessChange(userId);
  const chosen = access.pending?.kind === "collection" ? access.pending : null;
  const role = chosen?.role ?? row.role;
  const includeDescendants = chosen?.includeDescendants ?? row.include_descendants;
  const collectionId = row.collection_id;
  return (
    <div role="listitem" className="settings-list-row">
      <div className="flex items-center gap-3">
        <Folder className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <div className="min-w-0">
          <CollectionName row={row} />
          <p className="text-field text-muted-foreground">
            {t(includeDescendants ? "access.modelsWithSubcollections" : "access.models", {
              count: row.model_count,
            })}
          </p>
        </div>
      </div>
      <div>
        <AccessMenu
          label={uiText("Access to {name}", { name: row.name })}
          value={role}
          levels={collectionLevels()}
          disabled={access.busy}
          onChange={(next) =>
            void access.apply({ kind: "collection", collectionId, role: next, includeDescendants })
          }
        >
          {(close) => (
            <>
              <button
                type="button"
                role="menuitemcheckbox"
                aria-checked={includeDescendants}
                onClick={() => {
                  close();
                  void access.apply({
                    kind: "collection",
                    collectionId,
                    role,
                    includeDescendants: !includeDescendants,
                  });
                }}
                className="settings-access-toggle"
              >
                {uiText("Include sub-collections")}
                <span aria-hidden data-on={includeDescendants} className="settings-access-switch" />
              </button>
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  close();
                  void access.apply({ kind: "remove-collection", collectionId });
                }}
                className="settings-access-remove"
              >
                {uiText("Remove access")}
              </button>
            </>
          )}
        </AccessMenu>
      </div>
    </div>
  );
}

export function UserCollectionsCard({ person }: { person: UserRead }) {
  const { t } = useI18n();
  const { user } = useAuth();
  const [adding, setAdding] = useState(false);
  const grants = useInfiniteQuery(
    userCollectionsOptions(user?.is_superuser ? user.id : null, person.id),
  );
  const rows = grants.data?.pages.flatMap((page) => page.items) ?? [];
  const add = (
    <Button
      variant="outline"
      size="sm"
      disabled={!grants.isSuccess}
      onClick={() => setAdding(true)}
    >
      <Plus className="size-4" aria-hidden />
      {uiText("Add collections")}
    </Button>
  );
  return (
    <SettingsCard
      title={uiText("Collections")}
      description={uiText("Changes apply as soon as you choose them.")}
      action={add}
    >
      {grants.isPending ? (
        <p role="status" className="py-4 text-sm text-muted-foreground">
          {uiText("Loading…")}
        </p>
      ) : grants.isError ? (
        <ErrorState
          layout="inline"
          className="my-4"
          title={uiText("Collection access could not be loaded.")}
          message={userMessage(grants.error)}
          onRetry={() => void grants.refetch()}
          retrying={grants.isFetching}
        />
      ) : rows.length === 0 ? (
        <SettingsEmptyRow>{t("access.noCollections", { name: person.username })}</SettingsEmptyRow>
      ) : (
        <div role="list" aria-label={uiText("Collections")} className="settings-list">
          {rows.map((row) => (
            <CollectionRow key={row.collection_id} userId={person.id} row={row} />
          ))}
        </div>
      )}
      {grants.hasNextPage && (
        <div className="flex justify-center py-3">
          <Button
            variant="outline"
            size="sm"
            loading={grants.isFetchingNextPage}
            onClick={() => void grants.fetchNextPage()}
          >
            {uiText("Show more")}
          </Button>
        </div>
      )}
      {adding && (
        <AddCollectionsDialog person={person} grants={grants} onClose={() => setAdding(false)} />
      )}
    </SettingsCard>
  );
}
