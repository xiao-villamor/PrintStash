import { Loader2, RefreshCw, ShieldCheck } from "lucide-react";
import { CollectionPicker } from "@/components/collection-picker";
import { selectedOption } from "@/components/settings/settings-format";
import type { CollectionAccess } from "@/components/settings/use-collection-access";
import type { UserAdministration } from "@/components/settings/use-user-administration";
import { SettingsCard } from "@/components/settings-card";
import {
  SETTINGS_BUTTON as BTN_SECONDARY,
  SETTINGS_BUTTON_PRIMARY as BTN_PRIMARY,
  SETTINGS_FIELD as INPUT,
} from "@/components/settings-controls";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { CollectionRole } from "@/types";

const COLLECTION_ROLES = ["view", "edit", "admin"] as const satisfies readonly CollectionRole[];

interface CollectionAccessProps {
  access: CollectionAccess;
  accounts: UserAdministration;
}

function CollectionGrantForm({ access, accounts }: CollectionAccessProps) {
  useUiLocale();
  const { query, busy, collection, everyCollection } = access;
  return (
    <>
      <div className="settings-access-fields">
        <label className="settings-preference-row">
          <span className="text-field font-medium text-foreground">{uiText("User")}</span>
          <select
            value={access.accountId}
            disabled={accounts.query.isError || accounts.query.isPending}
            onChange={(event) =>
              access.chooseUser(event.target.value ? Number(event.target.value) : "")
            }
            className={INPUT}
          >
            <option value="">{uiText("Select user")}</option>
            {accounts.members.map((row) => (
              <option key={row.id} value={row.id}>
                {row.username}
              </option>
            ))}
          </select>
        </label>
        <div className="settings-preference-row">
          <span className="text-field font-medium text-foreground">{uiText("Collection")}</span>
          <DropdownMenu
            open={access.pickerOpen}
            onOpenChange={access.setPickerOpen}
            role="dialog"
            aria-label={uiText("Collection access")}
            align="start"
            portal
            contentClassName="w-80 max-w-[90vw] border border-border bg-popover p-2 text-popover-foreground shadow-lg"
            trigger={
              <button
                type="button"
                data-menu-trigger
                disabled={everyCollection}
                onClick={() => access.setPickerOpen((open) => !open)}
                aria-haspopup="dialog"
                aria-expanded={access.pickerOpen}
                className={cn(INPUT, "dropdown-field w-full truncate text-left")}
              >
                {everyCollection
                  ? uiText("All collections")
                  : (collection?.display_path ?? uiText("Select collection"))}
              </button>
            }
          >
            <CollectionPicker
              minRole="view"
              selectedPath={collection?.path ?? null}
              emptyLabel={uiText("No collections found.")}
              onSelect={access.chooseCollection}
            />
          </DropdownMenu>
        </div>
        <label className="settings-preference-row">
          <span className="text-field font-medium text-foreground">{uiText("Role")}</span>
          <select
            value={access.role}
            onChange={(event) =>
              access.setRole(selectedOption(COLLECTION_ROLES, event.target.value))
            }
            className={INPUT}
            disabled={
              accounts.query.isError ||
              accounts.query.isPending ||
              !access.accountId ||
              (!everyCollection && !collection)
            }
          >
            <option value="view">{uiText("View")}</option>
            <option value="edit">{uiText("Edit")}</option>
            <option value="admin">{uiText("Admin")}</option>
          </select>
        </label>
        <button
          type="button"
          onClick={() => (everyCollection ? access.setConfirmingAll(true) : void access.save())}
          disabled={!access.canGrant}
          className={`${BTN_PRIMARY} settings-access-submit`}
        >
          {busy === "save" ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <ShieldCheck className="h-3.5 w-3.5" />
          )}
          {uiText("Grant")}
        </button>
      </div>
      <div className="flex flex-wrap gap-x-6 gap-y-3">
        <label className="flex items-center gap-2 text-sm">
          <Checkbox
            ariaLabel={uiText("Select all collections")}
            checked={everyCollection}
            onChange={access.setEveryCollection}
            disabled={busy !== null}
          />
          {uiText("Select all collections")}
        </label>
        {!everyCollection && (
          <label className="flex items-center gap-2 text-sm">
            <Checkbox
              ariaLabel={uiText("Include sub-collections")}
              checked={access.includeDescendants}
              onChange={access.setIncludeDescendants}
              disabled={busy !== null || !collection || query.isPending || query.isError}
            />
            {uiText("Include sub-collections")}
          </label>
        )}
      </div>
      <ConfirmModal
        open={access.confirmingAll}
        onClose={() => access.setConfirmingAll(false)}
        onConfirm={() => void access.save()}
        title={uiText("Grant access to all collections?")}
        description={uiText(
          "This applies the selected role to every current top-level collection and its sub-collections. Existing grants on those top-level collections will be updated.",
        )}
        variant="default"
        confirmLabel={uiText("Grant access")}
        confirmDisabled={!access.canGrant}
        busy={busy === "save"}
      />
      {(!access.accountId || (!everyCollection && !collection)) && (
        <p className="settings-row-hint">
          {uiText("Choose a user and a collection to grant access.")}
        </p>
      )}
    </>
  );
}

function CollectionGrants({ access, accounts }: CollectionAccessProps) {
  useUiLocale();
  const { query, busy, collection, everyCollection } = access;
  return (
    <div role="list" aria-label={uiText("Collection access")} className="border-t border-border">
      {everyCollection ? (
        <p className="py-4 text-sm text-muted-foreground">
          {uiText(
            "All collections includes sub-collections. Select an individual collection to review its grants.",
          )}
        </p>
      ) : !collection ? (
        <p className="py-4 text-sm text-muted-foreground">
          {uiText("Select a collection to review grants.")}
        </p>
      ) : query.isError ? (
        <div role="alert" className="flex items-center gap-2 py-4 text-sm">
          <span>{uiText("Collection access could not be loaded.")}</span>
          <Button size="sm" variant="outline" onClick={() => void query.refetch()}>
            <RefreshCw className="h-4 w-4" aria-hidden />
            {uiText("Retry")}
          </Button>
        </div>
      ) : query.isPending ? (
        <p role="status" className="py-4 text-sm text-muted-foreground">
          {uiText("Loading…")}
        </p>
      ) : !access.accountId ? (
        <p className="py-4 text-sm text-muted-foreground">
          {uiText("Select a user to review collection grants.")}
        </p>
      ) : access.permissions.length === 0 ? (
        <p className="py-4 text-sm text-muted-foreground">
          {access.account?.username ?? uiText("User")}
          {uiText(" has no direct collection access.")}
        </p>
      ) : (
        access.permissions.map((row) => {
          const busyKey = `${row.collection_id}:${row.user_id}`;
          return (
            <div
              key={`${row.collection_id}:${row.user_id}`}
              role="listitem"
              className="settings-list-row"
            >
              <div className="min-w-0">
                <p className="settings-list-title truncate">
                  {collection?.display_path ??
                    uiText("Collection #{value1}", {
                      value1: String(row.collection_id),
                    })}
                </p>
                <p className="settings-list-meta">
                  {collection?.model_count ?? 0}
                  {uiText(" models")}
                  {" · "}
                  {row.include_descendants
                    ? uiText("Includes sub-collections")
                    : uiText("This collection only")}
                </p>
              </div>
              <div>
                <span className="settings-status">{row.role}</span>
                <button
                  type="button"
                  onClick={() => access.remove(row.collection_id, row.user_id)}
                  disabled={
                    accounts.query.isError ||
                    accounts.query.isPending ||
                    busy !== null ||
                    query.isError ||
                    query.isPending
                  }
                  className={cn(BTN_SECONDARY, "text-destructive")}
                  aria-label={uiText("Remove collection access")}
                >
                  {busy === busyKey && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                  {uiText("Remove")}
                </button>
              </div>
            </div>
          );
        })
      )}
    </div>
  );
}

export function CollectionAccessCard({ access, accounts }: CollectionAccessProps) {
  useUiLocale();
  return (
    <SettingsCard
      title={uiText("Collection access")}
      description={uiText("Assign view, edit, or admin access to collections for a user.")}
    >
      <div className="space-y-4 py-4">
        <CollectionGrantForm access={access} accounts={accounts} />
        <CollectionGrants access={access} accounts={accounts} />
      </div>
    </SettingsCard>
  );
}
