import { CreateUserDialog } from "@/components/settings/create-user-dialog";
import { formatDate } from "@/components/settings/settings-format";
import type { UserAdministration } from "@/components/settings/use-user-administration";
import { SettingsCard, SettingsRowMenu } from "@/components/settings-card";
import { SETTINGS_BUTTON as BTN_SECONDARY } from "@/components/settings-controls";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/lib/auth-context";
import { useI18n, useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

type UserRow = UserAdministration["users"][number];

function UserSummary({ row }: { row: UserRow }) {
  useUiLocale();
  const { user } = useAuth();
  return (
    <>
      <div className="flex min-w-0 items-center gap-3">
        <span
          aria-hidden
          className="flex size-8 shrink-0 items-center justify-center rounded-full bg-foreground/10 text-sm font-semibold uppercase"
        >
          {row.username.slice(0, 1)}
        </span>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <p className="settings-list-title wrap-anywhere">{row.username}</p>
            {row.id === user?.id && <Badge variant="secondary">{uiText("You")}</Badge>}
          </div>
          <p className="settings-list-meta wrap-anywhere">{row.email || uiText("No email")}</p>
        </div>
      </div>
      <div className="flex items-center gap-2 text-sm">
        <span
          aria-hidden
          className={cn(
            "size-1.5 shrink-0 rounded-full",
            !row.is_active
              ? "bg-destructive"
              : row.is_superuser
                ? "bg-primary"
                : "bg-muted-foreground/50",
          )}
        />
        {!row.is_active
          ? uiText("Disabled")
          : row.is_superuser
            ? uiText("Admin")
            : uiText("Member")}
      </div>
      <p className="text-sm text-muted-foreground">{formatDate(row.created_at)}</p>
    </>
  );
}

function UserActions({ row, accounts }: { row: UserRow; accounts: UserAdministration }) {
  useUiLocale();
  const { user } = useAuth();
  const { query, busy } = accounts;
  return (
    <div className="flex flex-wrap items-center justify-end gap-1.5">
      <button
        type="button"
        disabled={busy !== null || query.isError || query.isPending}
        onClick={() => accounts.password.ask(row.id)}
        className={BTN_SECONDARY}
      >
        {uiText("Reset password")}
      </button>
      <SettingsRowMenu
        label={uiText("More actions for {value1}", {
          value1: row.username,
        })}
        disabled={busy !== null || query.isError || query.isPending}
        items={[
          {
            label: row.is_superuser ? uiText("Remove admin") : uiText("Make admin"),
            onSelect: () => accounts.patchUser(row.id, { is_superuser: !row.is_superuser }),
          },
          {
            label: row.is_active ? uiText("Disable") : uiText("Enable"),
            danger: row.is_active,
            onSelect: () =>
              row.is_active
                ? accounts.deactivateUser(row.id)
                : accounts.patchUser(row.id, { is_active: true }),
          },
          ...(row.id === user?.id
            ? []
            : [
                {
                  label: uiText("Delete user…"),
                  danger: true,
                  onSelect: () => accounts.deletion.ask(row.id),
                },
              ]),
        ]}
      />
    </div>
  );
}

function UserDialogs({ row, accounts }: { row: UserRow; accounts: UserAdministration }) {
  useUiLocale();
  const { query, busy, deletion, password } = accounts;
  return (
    <>
      <ConfirmModal
        open={deletion.target === row.id}
        onClose={() => {
          if (busy !== row.id) deletion.close();
        }}
        onConfirm={() => void deletion.confirm(row.id)}
        busy={busy === row.id}
        confirmDisabled={!query.isSuccess || busy !== null}
        title={uiText("Delete user")}
        description={uiText(
          "{value1} will lose access and disappear from the user list. Their activity history will be kept.",
          { value1: row.username },
        )}
        confirmLabel={uiText("Delete user")}
      >
        {deletion.target === row.id && deletion.error && (
          <p role="alert" className="text-sm text-destructive">
            {deletion.error}
          </p>
        )}
      </ConfirmModal>
      <ConfirmModal
        open={password.target === row.id}
        onClose={password.close}
        onConfirm={() => void password.confirm(row.id)}
        variant="default"
        busy={busy === row.id}
        title={uiText("Reset password")}
        description={uiText("Set a new password for {value1}.", {
          value1: row.username,
        })}
        confirmLabel={uiText("Reset password")}
        confirmDisabled={
          busy !== null ||
          query.isError ||
          query.isPending ||
          (password.drafts[row.id]?.trim().length ?? 0) < 8
        }
      >
        <label className="grid gap-2 text-sm font-medium">
          {uiText("New password")}
          <Input
            value={password.drafts[row.id] ?? ""}
            onChange={(event) => password.edit(row.id, event.target.value)}
            type="password"
            autoComplete="new-password"
          />
        </label>
      </ConfirmModal>
    </>
  );
}

export function UsersCard({ accounts }: { accounts: UserAdministration }) {
  const { t } = useI18n();
  const { query, users } = accounts;
  return (
    <SettingsCard
      title={uiText("Users")}
      description={uiText("Manage accounts, administrator access, and passwords.")}
      action={
        <Button size="sm" onClick={accounts.creation.start} disabled={query.isError}>
          {t("Create user")}
        </Button>
      }
    >
      <div className="space-y-4 py-4">
        <CreateUserDialog accounts={accounts} />

        <div className="space-y-2">
          {query.isError && (
            <div role="alert" className="flex items-center gap-2 text-sm">
              <p>{t("settings.accountUsersFailed")}</p>
              <Button size="sm" variant="outline" onClick={() => void query.refetch()}>
                {t("Retry")}
              </Button>
            </div>
          )}
          {query.isPending ? (
            <p role="status">{t("Loading…")}</p>
          ) : query.isError && users.length === 0 ? null : users.length === 0 ? (
            <p className="text-sm text-muted-foreground">{uiText("No users.")}</p>
          ) : (
            <div className="settings-users-table">
              <div
                aria-hidden
                data-user-columns
                className="items-center pb-3 text-sm text-muted-foreground"
              >
                <span>{uiText("User")}</span>
                <span>{uiText("Role")}</span>
                <span>{uiText("Created")}</span>
                <span />
              </div>
              {users.map((row) => (
                <div
                  key={row.id}
                  role="group"
                  aria-label={`${uiText("User")}: ${row.username}`}
                  data-user-columns
                  className="border-t border-border py-3"
                >
                  <div data-user-columns className="items-center">
                    <UserSummary row={row} />
                    <UserActions row={row} accounts={accounts} />
                  </div>
                  <UserDialogs row={row} accounts={accounts} />
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </SettingsCard>
  );
}
