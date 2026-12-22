import { useEffect, useState } from "react";
import { useAccountGuard } from "@/components/settings/use-account-guard";
import type { UserAdministration } from "@/components/settings/use-user-administration";
import { useAuth } from "@/lib/auth-context";
import { onAuthChange } from "@/lib/auth-store";
import { uiText } from "@/lib/locale";
import { usePrinters } from "@/lib/queries";
import {
  accessDenied,
  usePrinterAccess,
  usePrinterAccessCommand,
} from "@/lib/queries/settings-access";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { PrinterRole } from "@/types";

export type PrinterGrants = ReturnType<typeof usePrinterGrants>;

/** Who may use which printer, and the grant being prepared. */
export function usePrinterGrants(shown: boolean, accounts: UserAdministration) {
  const { user } = useAuth();
  const accountCurrent = useAccountGuard();
  const { query: usersQuery, users } = accounts;
  const actorId = user?.is_superuser ? user.id : null;
  const printerCommand = usePrinterAccessCommand();
  const accessPrintersQuery = usePrinters({
    enabled: actorId !== null && shown,
  });
  const accessPrinters =
    accessPrintersQuery.isError && accessDenied(accessPrintersQuery.error)
      ? []
      : (accessPrintersQuery.data ?? []);
  const [chosenPrinterAccessUserId, setPrinterAccessUserId] = useState<number | "">("");
  const printerAccessUserId = users.some(
    (row) => row.id === chosenPrinterAccessUserId && !row.is_superuser,
  )
    ? chosenPrinterAccessUserId
    : "";
  const [accessPrinterId, setAccessPrinterId] = useState<number | "">("");
  const [printerAccessRole, setPrinterAccessRole] = useState<PrinterRole>("view");
  const printerAccess = usePrinterAccess(
    actorId,
    accessPrinters,
    shown &&
      !!printerAccessUserId &&
      !usersQuery.isError &&
      !usersQuery.isPending &&
      !accessPrintersQuery.isError,
  );
  const printerPermissions = printerAccess.flatMap(({ query }) =>
    query.isError && accessDenied(query.error) ? [] : (query.data ?? []),
  );
  const selectedPrinterRead = printerAccess.find(
    ({ printer }) => printer.id === accessPrinterId,
  )?.query;
  const printerAccessBusy = printerCommand.isPending
    ? printerCommand.variables.kind === "grant"
      ? "save"
      : `${printerCommand.variables.printerId}:${printerCommand.variables.targetUserId}`
    : null;
  useEffect(
    () =>
      onAuthChange(() => {
        setPrinterAccessUserId("");
        setAccessPrinterId("");
        setPrinterAccessRole("view");
      }),
    [],
  );

  async function savePrinterAccess() {
    if (
      !user?.is_superuser ||
      usersQuery.isError ||
      usersQuery.isPending ||
      accessPrintersQuery.isError ||
      selectedPrinterRead?.isError ||
      !selectedPrinterRead?.isSuccess ||
      printerAccessBusy !== null ||
      !printerAccessUserId ||
      !accessPrinterId
    )
      return;
    const session = getSessionVersion();
    try {
      await printerCommand.mutateAsync({
        kind: "grant",
        actorId: user.id,
        session,
        printerId: accessPrinterId,
        targetUserId: printerAccessUserId,
        role: printerAccessRole,
      });
      if (accountCurrent(session)) toast.success(uiText("Printer access saved."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }
  async function removePrinterAccess(printerId: number, targetUserId: number) {
    const read = printerAccess.find(({ printer }) => printer.id === printerId)?.query;
    if (
      !user?.is_superuser ||
      usersQuery.isError ||
      usersQuery.isPending ||
      accessPrintersQuery.isError ||
      read?.isError ||
      !read?.isSuccess ||
      printerAccessBusy !== null
    )
      return;
    const session = getSessionVersion();
    try {
      await printerCommand.mutateAsync({
        kind: "revoke",
        actorId: user.id,
        session,
        printerId,
        targetUserId,
      });
      if (accountCurrent(session)) toast.success(uiText("Printer access removed."));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }

  function choosePrinter(printerId: number | "") {
    setAccessPrinterId(printerId);
    const existing = printerPermissions.find(
      (row) => row.printer_id === printerId && row.user_id === printerAccessUserId,
    );
    setPrinterAccessRole(existing?.role ?? "view");
  }

  return {
    printersQuery: accessPrintersQuery,
    printers: accessPrinters,
    reads: printerAccess,
    selectedRead: selectedPrinterRead,
    permissions: printerAccessUserId
      ? printerPermissions.filter((row) => row.user_id === printerAccessUserId)
      : [],
    busy: printerAccessBusy,
    accountId: printerAccessUserId,
    account: users.find((row) => row.id === printerAccessUserId),
    chooseUser(id: number | "") {
      setPrinterAccessUserId(id);
      setAccessPrinterId("");
    },
    printerId: accessPrinterId,
    choosePrinter,
    role: printerAccessRole,
    setRole: setPrinterAccessRole,
    save: savePrinterAccess,
    remove: removePrinterAccess,
  };
}
