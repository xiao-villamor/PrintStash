import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAccountGuard } from "@/components/settings/use-account-guard";
import type { UserAdministration } from "@/components/settings/use-user-administration";
import { useAuth } from "@/lib/auth-context";
import { onAuthChange } from "@/lib/auth-store";
import { uiText } from "@/lib/locale";
import {
  accessDenied,
  collectionAccessOptions,
  useCollectionAccessCommand,
} from "@/lib/queries/settings-access";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { CollectionNodeRead, CollectionRole } from "@/types";

export type CollectionAccess = ReturnType<typeof useCollectionAccess>;

/** Who may open which collection, and the grant being prepared. */
export function useCollectionAccess(shown: boolean, accounts: UserAdministration) {
  const { user } = useAuth();
  const accountCurrent = useAccountGuard();
  const { query: usersQuery, users } = accounts;
  const [grantAllCollections, setGrantAllCollections] = useState(false);
  const [allCollectionsConfirmOpen, setAllCollectionsConfirmOpen] = useState(false);
  const [includeDescendantsDraft, setIncludeDescendantsDraft] = useState<boolean | null>(null);
  const [accessCollection, setAccessCollection] = useState<CollectionNodeRead | null>(null);
  const [accessPickerOpen, setAccessPickerOpen] = useState(false);
  const [chosenAccessUserId, setAccessUserId] = useState<number | "">("");
  const accessUserId = users.some((row) => row.id === chosenAccessUserId && !row.is_superuser)
    ? chosenAccessUserId
    : "";
  const [accessRole, setAccessRole] = useState<CollectionRole>("view");
  const collectionCommand = useCollectionAccessCommand();
  const accessBusy = collectionCommand.isPending
    ? collectionCommand.variables.kind !== "revoke"
      ? "save"
      : `${collectionCommand.variables.collectionId}:${collectionCommand.variables.targetUserId}`
    : null;
  const accessCollectionId = grantAllCollections ? null : (accessCollection?.id ?? null);
  const actorId = user?.is_superuser ? user.id : null;
  const collectionPermissionsQuery = useQuery({
    ...collectionAccessOptions(actorId, accessCollectionId),
    enabled: actorId !== null && accessCollectionId !== null && shown,
  });
  const collectionPermissions =
    collectionPermissionsQuery.isError && accessDenied(collectionPermissionsQuery.error)
      ? []
      : (collectionPermissionsQuery.data ?? []);
  const selectedUserPermission = collectionPermissions.find((row) => row.user_id === accessUserId);
  const includeDescendants =
    includeDescendantsDraft ?? selectedUserPermission?.include_descendants ?? true;
  const canGrantCollectionAccess =
    !usersQuery.isError &&
    !usersQuery.isPending &&
    accessUserId !== "" &&
    accessBusy === null &&
    (grantAllCollections ||
      (accessCollection !== null &&
        !collectionPermissionsQuery.isPending &&
        !collectionPermissionsQuery.isError));
  useEffect(
    () =>
      onAuthChange(() => {
        setAccessCollection(null);
        setGrantAllCollections(false);
        setAllCollectionsConfirmOpen(false);
        setIncludeDescendantsDraft(null);
        setAccessPickerOpen(false);
        setAccessUserId("");
        setAccessRole("view");
      }),
    [],
  );

  async function saveCollectionAccess() {
    if (!user?.is_superuser || !canGrantCollectionAccess) return;
    const session = getSessionVersion();
    const grant = { actorId: user.id, session, targetUserId: accessUserId, role: accessRole };
    try {
      if (grantAllCollections) {
        await collectionCommand.mutateAsync({ ...grant, kind: "grant-all" });
        if (accountCurrent(session)) {
          setAllCollectionsConfirmOpen(false);
          toast.success(uiText("Access granted to all collections."));
        }
      } else if (accessCollection !== null) {
        await collectionCommand.mutateAsync({
          ...grant,
          kind: "grant",
          collectionId: accessCollection.id,
          includeDescendants,
        });
        if (accountCurrent(session)) toast.success(uiText("Collection access saved."));
      }
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function removeCollectionAccess(collectionId: number, targetUserId: number) {
    if (
      !user?.is_superuser ||
      usersQuery.isError ||
      usersQuery.isPending ||
      collectionPermissionsQuery.isError ||
      collectionPermissionsQuery.isPending ||
      accessBusy !== null
    )
      return;
    const session = getSessionVersion();
    try {
      await collectionCommand.mutateAsync({
        kind: "revoke",
        actorId: user.id,
        session,
        collectionId,
        targetUserId,
      });
      if (accountCurrent(session)) toast.success(uiText("Collection access removed."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }

  function chooseUser(id: number | "") {
    setAccessUserId(id);
    setIncludeDescendantsDraft(null);
  }
  function chooseCollection(collection: CollectionNodeRead | null) {
    setAccessCollection(collection);
    setIncludeDescendantsDraft(null);
    setAccessPickerOpen(false);
  }

  return {
    query: collectionPermissionsQuery,
    permissions: accessUserId
      ? collectionPermissions.filter((row) => row.user_id === accessUserId)
      : [],
    busy: accessBusy,
    canGrant: canGrantCollectionAccess,
    accountId: accessUserId,
    account: users.find((row) => row.id === accessUserId),
    chooseUser,
    collection: accessCollection,
    chooseCollection,
    pickerOpen: accessPickerOpen,
    setPickerOpen: setAccessPickerOpen,
    role: accessRole,
    setRole: setAccessRole,
    everyCollection: grantAllCollections,
    setEveryCollection: setGrantAllCollections,
    includeDescendants,
    setIncludeDescendants: setIncludeDescendantsDraft,
    confirmingAll: allCollectionsConfirmOpen,
    setConfirmingAll: setAllCollectionsConfirmOpen,
    save: saveCollectionAccess,
    remove: removeCollectionAccess,
  };
}
