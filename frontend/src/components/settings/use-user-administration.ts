import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAccountGuard } from "@/components/settings/use-account-guard";
import { useAuth } from "@/lib/auth-context";
import { onAuthChange } from "@/lib/auth-store";
import { parseApiError, userMessage } from "@/lib/errors";
import { useFormValidation } from "@/lib/form-validation";
import { uiText } from "@/lib/locale";
import { adminUsersOptions, useAdminUserCommand } from "@/lib/queries/settings-account";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { UserUpdate } from "@/types";

export type UserAdministration = ReturnType<typeof useUserAdministration>;

export type UserDirectory = UserAdministration["directory"];

const EMPTY_CREATE_USER = { username: "", email: "", password: "", confirmation: "" };

export function useUserList(shown: boolean) {
  const accountCurrent = useAccountGuard();
  const { user } = useAuth();
  const usersQuery = useQuery({
    ...adminUsersOptions(user?.is_superuser ? user.id : null),
    enabled: !!user?.is_superuser && shown,
  });
  const userCommand = useAdminUserCommand();
  const usersDenied =
    usersQuery.isError && [401, 403, 404].includes(parseApiError(usersQuery.error).status);
  const users = user?.is_superuser && !usersDenied ? (usersQuery.data ?? []) : [];
  const usersBusy = userCommand.isPending
    ? userCommand.variables.kind === "create"
      ? "create"
      : userCommand.variables.id
    : null;
  const blocked = usersBusy !== null || usersQuery.isError || usersQuery.isPending;
  async function patchUser(id: number, payload: UserUpdate) {
    if (!user?.is_superuser || blocked) return;
    const session = getSessionVersion();
    try {
      await userCommand.mutateAsync({ kind: "update", id, payload, userId: user.id, session });
      if (accountCurrent(session)) toast.success(uiText("User updated."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function deactivateUser(id: number) {
    if (!user?.is_superuser || blocked) return;
    const session = getSessionVersion();
    try {
      await userCommand.mutateAsync({ kind: "deactivate", id, userId: user.id, session });
      if (accountCurrent(session)) toast.success(uiText("User deactivated."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }

  return {
    user,
    accountCurrent,
    usersQuery,
    userCommand,
    users,
    usersBusy,
    blocked,
    patchUser,
    deactivateUser,
  };
}

function useCreateUserForm() {
  const [draft, setDraft] = useState(EMPTY_CREATE_USER);
  const [passwordsShown, setPasswordsShown] = useState(false);
  const [open, setOpen] = useState(false);
  const validation = useFormValidation();
  function close() {
    setOpen(false);
    setPasswordsShown(false);
  }
  useEffect(
    () =>
      onAuthChange(() => {
        setDraft(EMPTY_CREATE_USER);
        setPasswordsShown(false);
        setOpen(false);
      }),
    [],
  );
  return {
    draft,
    setDraft,
    passwordsShown,
    setPasswordsShown,
    validation,
    open,
    setOpen,
    close,
    finish(sent: typeof EMPTY_CREATE_USER) {
      setDraft((current) => (current === sent ? EMPTY_CREATE_USER : current));
      close();
    },
  };
}

/** The accounts of this Vault, with the changes to them that are still being written. */
export function useUserAdministration(
  list: ReturnType<typeof useUserList>,
  shown: boolean,
  onOpenUser: (id: number | null) => void,
) {
  const { user, accountCurrent, usersQuery, userCommand, users, usersBusy, blocked } = list;
  const shownNow = useRef(shown);
  useEffect(() => {
    shownNow.current = shown;
  }, [shown]);
  const creation = useCreateUserForm();
  const [deleteUserTarget, setDeleteUserTarget] = useState<number | null>(null);
  const [deleteUserError, setDeleteUserError] = useState<string | null>(null);
  const [passwordTarget, setPasswordTarget] = useState<number | null>(null);
  const [passwordDrafts, setPasswordDrafts] = useState<Record<number, string>>({});
  useEffect(
    () =>
      onAuthChange(() => {
        setDeleteUserTarget(null);
        setDeleteUserError(null);
        setPasswordDrafts({});
        setPasswordTarget(null);
      }),
    [],
  );

  const { setOpen } = creation;
  const directory = useMemo(
    () => ({
      query: list.usersQuery,
      users: list.users,
      blocked: list.blocked,
      patchUser: list.patchUser,
      deactivateUser: list.deactivateUser,
      startCreation: () => setOpen(true),
      askPassword: setPasswordTarget,
      askDelete(id: number) {
        setDeleteUserError(null);
        setDeleteUserTarget(id);
      },
    }),
    [list, setOpen],
  );

  async function createUser() {
    if (!user?.is_superuser || blocked) return;
    const captured = creation.draft;
    const username = captured.username.trim();
    const password = captured.password;
    if (username.length < 3 || password.length < 8 || password !== captured.confirmation) return;
    const session = getSessionVersion();
    try {
      const created = await userCommand.mutateAsync({
        kind: "create",
        userId: user.id,
        session,
        payload: { username, password, email: captured.email.trim() || null },
      });
      if (!accountCurrent(session)) return;
      creation.finish(captured);
      toast.success(uiText("User created. Choose what they can open."));
      if (created && shownNow.current) onOpenUser(created.id);
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function resetUserPassword(id: number) {
    if (!user?.is_superuser || blocked) return;
    const captured = passwordDrafts[id];
    const password = captured?.trim();
    if (!password || password.length < 8) return;
    const session = getSessionVersion();
    try {
      await userCommand.mutateAsync({ kind: "password", id, password, userId: user.id, session });
      if (!accountCurrent(session)) return;
      setPasswordDrafts((current) =>
        current[id] === captured ? { ...current, [id]: "" } : current,
      );
      setPasswordTarget(null);
      toast.success(uiText("Password reset."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function deleteUser(id: number) {
    if (!user?.is_superuser || id === user.id || usersBusy !== null || !usersQuery.isSuccess)
      return;
    setDeleteUserError(null);
    const session = getSessionVersion();
    try {
      await userCommand.mutateAsync({ kind: "remove", id, userId: user.id, session });
      if (!accountCurrent(session)) return;
      setDeleteUserTarget(null);
      if (shownNow.current) onOpenUser(null);
      toast.success(uiText("User deleted."));
    } catch (error) {
      if (accountCurrent(session)) setDeleteUserError(userMessage(error));
    }
  }

  return {
    query: usersQuery,
    users,
    busy: usersBusy,
    blocked,
    directory,
    creation: {
      ...creation,
      close: () => {
        if (usersBusy !== "create") creation.close();
      },
      submit: createUser,
    },
    deletion: {
      target: deleteUserTarget,
      error: deleteUserError,
      close: () => setDeleteUserTarget(null),
      confirm: deleteUser,
    },
    password: {
      target: passwordTarget,
      drafts: passwordDrafts,
      edit: (id: number, text: string) =>
        setPasswordDrafts((current) => ({ ...current, [id]: text })),
      close: () => setPasswordTarget(null),
      confirm: resetUserPassword,
    },
  };
}
