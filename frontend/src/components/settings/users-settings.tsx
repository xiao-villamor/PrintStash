import { CreateUserDialog } from "@/components/settings/create-user-dialog";
import { UserDialogs } from "@/components/settings/user-dialogs";
import { UserPage } from "@/components/settings/user-page";
import { useUserAdministration } from "@/components/settings/use-user-administration";
import { UsersCard } from "@/components/settings/users-card";
import "./access-settings.css";

/**
 * The accounts of this Vault: a list of people, and a page for each of them.
 *
 * It stays mounted while another section is open, so an unfinished account and a
 * change still being written outlast the visit.
 */
export function UsersSettings({
  active,
  userId,
  onOpenUser,
}: {
  active: boolean;
  /** The person whose page is open, or null for the list. */
  userId: number | null;
  onOpenUser: (id: number | null) => void;
}) {
  const accounts = useUserAdministration(active, onOpenUser);
  if (!active) return null;
  return (
    <div className="settings-grouped">
      <CreateUserDialog accounts={accounts} />
      <UserDialogs accounts={accounts} />
      {userId === null ? (
        <UsersCard accounts={accounts} onOpen={onOpenUser} />
      ) : (
        <UserPage userId={userId} accounts={accounts} onBack={() => onOpenUser(null)} />
      )}
    </div>
  );
}
