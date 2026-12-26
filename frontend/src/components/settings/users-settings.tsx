import { CreateUserDialog } from "@/components/settings/create-user-dialog";
import { UserDialogs } from "@/components/settings/user-dialogs";
import { UserPage } from "@/components/settings/user-page";
import { useUserAdministration, useUserList } from "@/components/settings/use-user-administration";
import { UsersCard } from "@/components/settings/users-card";
import "./access-settings.css";

type UsersSettingsProps = {
  active: boolean;
  userId: number | null;
  onOpenUser: (id: number | null) => void;
};

/**
 * The accounts of this Vault: a list of people, and a page for each of them.
 *
 * It stays mounted while another section is open, so an unfinished account and a
 * change still being written outlast the visit.
 */
export function UsersSettings(props: UsersSettingsProps) {
  const list = useUserList(props.active);
  return <AccountWorkspace {...props} list={list} />;
}

function AccountWorkspace({
  list,
  active,
  userId,
  onOpenUser,
}: UsersSettingsProps & { list: ReturnType<typeof useUserList> }) {
  const accounts = useUserAdministration(list, active, onOpenUser);
  if (!active) return null;
  return (
    <div className="settings-grouped">
      <CreateUserDialog accounts={accounts} />
      <UserDialogs accounts={accounts} />
      {userId === null ? (
        <UsersCard accounts={accounts.directory} onOpen={onOpenUser} />
      ) : (
        <UserPage userId={userId} accounts={accounts.directory} onBack={() => onOpenUser(null)} />
      )}
    </div>
  );
}
