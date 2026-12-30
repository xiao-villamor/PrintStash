import { ChevronLeft, ShieldCheck } from "lucide-react";
import type { UserDirectory } from "@/components/settings/use-user-administration";
import { UserCollectionsCard } from "@/components/settings/user-collections-card";
import { UserMenu } from "@/components/settings/user-dialogs";
import { UserAvatar } from "@/components/user-avatar";
import { UserStatus } from "@/components/settings/user-identity";
import { UserPrintersCard } from "@/components/settings/user-printers-card";
import { SettingsCard, SettingsEmptyRow } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { UserRead } from "@/types";

function Person({ person, accounts }: { person: UserRead; accounts: UserDirectory }) {
  useUiLocale();
  return (
    <>
      <div className="flex flex-wrap items-center gap-4">
        <UserAvatar user={person} className="size-12 text-lg" />
        <div className="min-w-0 flex-1">
          <h2 className="text-lg font-semibold tracking-tight wrap-anywhere">{person.username}</h2>
          <div className="flex flex-wrap items-center gap-x-3 text-sm">
            <UserStatus row={person} />
            <span className="text-muted-foreground wrap-anywhere">
              {person.email || uiText("No email")}
            </span>
          </div>
        </div>
        <div className="flex items-center gap-1">
          <Button
            variant="outline"
            size="sm"
            disabled={accounts.blocked}
            onClick={() => accounts.askPassword(person.id)}
          >
            {uiText("Reset password")}
          </Button>
          <UserMenu row={person} accounts={accounts} />
        </div>
      </div>
      {person.is_superuser ? (
        <div className="flex items-start gap-3 rounded-lg border border-border bg-card px-5 py-3.5">
          <ShieldCheck className="mt-1 size-4 shrink-0 text-muted-foreground" aria-hidden />
          <div>
            <p className="text-sm font-medium">{uiText("Administrators can open everything")}</p>
            <p className="text-field text-muted-foreground">
              {uiText(
                "Every collection, printer, camera and setting. Change this person to a member to choose what they can use.",
              )}
            </p>
          </div>
        </div>
      ) : (
        <>
          <UserCollectionsCard person={person} />
          <UserPrintersCard userId={person.id} />
        </>
      )}
    </>
  );
}

/** One account and everything it can open, on one page. */
export function UserPage({
  userId,
  accounts,
  onBack,
}: {
  userId: number;
  accounts: UserDirectory;
  onBack: () => void;
}) {
  useUiLocale();
  const { query, users } = accounts;
  const person = users.find((row) => row.id === userId);
  return (
    <>
      <Button variant="ghost" size="sm" className="-mb-4 -ms-2 self-start px-2" onClick={onBack}>
        <ChevronLeft className="size-4" aria-hidden />
        {uiText("Users")}
      </Button>
      {person ? (
        <Person key={person.id} person={person} accounts={accounts} />
      ) : query.isPending ? (
        <p role="status" className="text-sm text-muted-foreground">
          {uiText("Loading…")}
        </p>
      ) : query.isError ? (
        <ErrorState
          layout="inline"
          message={userMessage(query.error)}
          onRetry={() => void query.refetch()}
          retrying={query.isFetching}
        />
      ) : (
        <SettingsCard title={uiText("Users")} hideHeader>
          <SettingsEmptyRow>{uiText("This account no longer exists.")}</SettingsEmptyRow>
        </SettingsCard>
      )}
    </>
  );
}
