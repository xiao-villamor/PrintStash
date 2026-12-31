import { memo } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronRight, Plus } from "lucide-react";
import { formatDate } from "@/components/settings/settings-format";
import type { UserDirectory } from "@/components/settings/use-user-administration";
import { UserMenu } from "@/components/settings/user-dialogs";
import { UserAvatar } from "@/components/user-avatar";
import { UserStatus } from "@/components/settings/user-identity";
import { SettingsCard } from "@/components/settings-card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { useAuth } from "@/lib/auth-context";
import { userMessage } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { userAccessOptions } from "@/lib/queries/settings-access";
import { cn } from "@/lib/utils";
import type { UserAccessOverview, UserRead } from "@/types";

function AccessCells({ row, access }: { row: UserRead; access: UserAccessOverview | undefined }) {
  const { t } = useI18n();
  if (row.is_superuser)
    return (
      <>
        <span role="cell">{uiText("Everything")}</span>
        <span role="cell">{uiText("Everything")}</span>
      </>
    );
  const counts = access?.users.find((item) => item.user_id === row.id);
  if (!access || !counts)
    return (
      <>
        <span role="cell" />
        <span role="cell" />
      </>
    );
  return (
    <>
      <span role="cell" className={cn(counts.collections === 0 && "text-muted-foreground")}>
        {counts.collections === 0
          ? uiText("None")
          : t("access.collections", { count: counts.collections })}
      </span>
      <span role="cell" className={cn(counts.printers === 0 && "text-muted-foreground")}>
        {counts.printers === 0
          ? uiText("None")
          : t("access.printersOf", { count: access.printer_count, held: counts.printers })}
      </span>
    </>
  );
}

function PersonRow({
  row,
  accounts,
  access,
  onOpen,
}: {
  row: UserRead;
  accounts: UserDirectory;
  access: UserAccessOverview | undefined;
  onOpen: (id: number) => void;
}) {
  const { t } = useI18n();
  const { user } = useAuth();
  return (
    <div role="row" aria-label={row.username} className="settings-table-row settings-table-link">
      <div role="cell" className="flex min-w-0 items-center gap-3">
        <UserAvatar user={row} />
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => onOpen(row.id)}
              aria-label={t("access.openPerson", { name: row.username })}
              className="settings-table-open text-start font-semibold wrap-anywhere"
            >
              {row.username}
            </button>
            {row.id === user?.id && <Badge variant="secondary">{uiText("You")}</Badge>}
          </div>
          <p className="text-field text-muted-foreground wrap-anywhere">
            {row.email || uiText("No email")}
          </p>
        </div>
      </div>
      <span role="cell">
        <UserStatus row={row} />
      </span>
      <AccessCells row={row} access={access} />
      <span role="cell" className="text-muted-foreground">
        {formatDate(row.created_at)}
      </span>
      <div role="cell" className="flex items-center justify-end gap-1">
        <UserMenu row={row} accounts={accounts} withPassword />
        <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
      </div>
    </div>
  );
}

/** Everyone who can sign in, with how much each of them can reach. */
export const UsersCard = memo(function UsersCard({
  accounts,
  onOpen,
}: {
  accounts: UserDirectory;
  onOpen: (id: number) => void;
}) {
  const { t } = useI18n();
  const { user } = useAuth();
  const { query, users } = accounts;
  const access = useQuery(userAccessOptions(user?.is_superuser ? user.id : null));
  return (
    <SettingsCard
      title={query.isSuccess ? t("access.people", { count: users.length }) : uiText("Users")}
      action={
        <Button size="sm" onClick={accounts.startCreation} disabled={query.isError}>
          <Plus className="size-4" aria-hidden />
          {t("Create user")}
        </Button>
      }
    >
      {query.isError && (
        <ErrorState
          layout="inline"
          className="my-4"
          title={t("settings.accountUsersFailed")}
          message={userMessage(query.error)}
          onRetry={() => void query.refetch()}
          retrying={query.isFetching}
        />
      )}
      {access.isError && !query.isError && (
        <ErrorState
          layout="inline"
          className="my-4"
          title={uiText("What each person can open could not be loaded.")}
          message={userMessage(access.error)}
          onRetry={() => void access.refetch()}
          retrying={access.isFetching}
        />
      )}
      {query.isPending ? (
        <p role="status" className="py-4 text-sm text-muted-foreground">
          {t("Loading…")}
        </p>
      ) : users.length === 0 ? null : (
        <div
          role="table"
          aria-label={uiText("Users")}
          className="settings-table"
          data-table="users"
        >
          <div role="row" className="settings-table-head">
            <span role="columnheader">{uiText("Person")}</span>
            <span role="columnheader">{uiText("Role")}</span>
            <span role="columnheader">{uiText("Collections")}</span>
            <span role="columnheader">{uiText("Printers")}</span>
            <span role="columnheader">{uiText("Created")}</span>
            <span role="columnheader">
              <span className="sr-only">{uiText("Actions")}</span>
            </span>
          </div>
          {users.map((row) => (
            <PersonRow
              key={row.id}
              row={row}
              accounts={accounts}
              access={access.data}
              onOpen={onOpen}
            />
          ))}
        </div>
      )}
    </SettingsCard>
  );
});
