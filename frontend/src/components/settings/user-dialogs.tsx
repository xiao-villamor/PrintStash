import type {
  UserAdministration,
  UserDirectory,
} from "@/components/settings/use-user-administration";
import { SettingsRowMenu } from "@/components/settings-card";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/lib/auth-context";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { UserRead } from "@/types";

/** Everything about an account that is not what it can open. */
export function UserMenu({
  row,
  accounts,
  withPassword = false,
}: {
  row: UserRead;
  accounts: UserDirectory;
  withPassword?: boolean;
}) {
  useUiLocale();
  const { user } = useAuth();
  return (
    <SettingsRowMenu
      label={uiText("More actions for {value1}", { value1: row.username })}
      disabled={accounts.blocked}
      items={[
        ...(withPassword
          ? [
              {
                label: uiText("Reset password"),
                onSelect: () => accounts.askPassword(row.id),
              },
            ]
          : []),
        {
          label: row.is_superuser ? uiText("Remove admin") : uiText("Make admin"),
          onSelect: () => void accounts.patchUser(row.id, { is_superuser: !row.is_superuser }),
        },
        {
          label: row.is_active ? uiText("Disable") : uiText("Enable"),
          danger: row.is_active,
          onSelect: () =>
            void (row.is_active
              ? accounts.deactivateUser(row.id)
              : accounts.patchUser(row.id, { is_active: true })),
        },
        ...(row.id === user?.id
          ? []
          : [
              {
                label: uiText("Delete user…"),
                danger: true,
                onSelect: () => accounts.askDelete(row.id),
              },
            ]),
      ]}
    />
  );
}

/** One confirmation at a time, for whichever account asked for it. */
export function UserDialogs({ accounts }: { accounts: UserAdministration }) {
  useUiLocale();
  const { query, busy, users, deletion, password } = accounts;
  const removing = users.find((row) => row.id === deletion.target);
  const resetting = users.find((row) => row.id === password.target);
  return (
    <>
      {removing && (
        <ConfirmModal
          open
          onClose={() => {
            if (busy !== removing.id) deletion.close();
          }}
          onConfirm={() => void deletion.confirm(removing.id)}
          busy={busy === removing.id}
          confirmDisabled={!query.isSuccess || busy !== null}
          title={uiText("Delete user")}
          description={uiText(
            "{value1} will lose access and disappear from the user list. Their activity history will be kept.",
            { value1: removing.username },
          )}
          confirmLabel={uiText("Delete user")}
        >
          {deletion.error && (
            <p role="alert" className="text-sm text-destructive">
              {deletion.error}
            </p>
          )}
        </ConfirmModal>
      )}
      {resetting && (
        <ConfirmModal
          open
          onClose={password.close}
          onConfirm={() => void password.confirm(resetting.id)}
          variant="default"
          busy={busy === resetting.id}
          title={uiText("Reset password")}
          description={uiText("Set a new password for {value1}.", { value1: resetting.username })}
          confirmLabel={uiText("Reset password")}
          confirmDisabled={
            accounts.blocked || (password.drafts[resetting.id]?.trim().length ?? 0) < 8
          }
        >
          <label className="grid gap-2 text-sm font-medium">
            {uiText("New password")}
            <Input
              value={password.drafts[resetting.id] ?? ""}
              onChange={(event) => password.edit(resetting.id, event.target.value)}
              type="password"
              autoComplete="new-password"
            />
          </label>
        </ConfirmModal>
      )}
    </>
  );
}
