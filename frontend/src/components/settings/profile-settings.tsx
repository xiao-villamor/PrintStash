import { useRef } from "react";
import { SettingsCard } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { UserAvatar } from "@/components/user-avatar";
import type { StoredUser } from "@/lib/auth-store";
import { ApiError } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { useProfilePhoto } from "@/lib/queries/profile-photo";
import { getSessionVersion } from "@/lib/session-transport";

export function ProfileSettings({ user }: { user: StoredUser }) {
  useUiLocale();
  const picker = useRef<HTMLInputElement>(null);
  const photo = useProfilePhoto(user.id);
  const action = user.avatar_version ? uiText("profile.change") : uiText("profile.add");
  const invalid = photo.error instanceof ApiError && [413, 422].includes(photo.error.status);
  function save(file: File | null) {
    if (!photo.isPending) photo.mutate({ file, session: getSessionVersion() });
  }
  return (
    <SettingsCard title={uiText("profile.photo")} className="max-w-2xl">
      <div className="flex items-center gap-4 p-4" aria-busy={photo.isPending}>
        <UserAvatar user={user} className="size-20 text-2xl" />
        <div className="min-w-0 space-y-2">
          <p className="truncate text-sm font-semibold">{user.username}</p>
          <div className="flex flex-wrap gap-2">
            <input
              ref={picker}
              type="file"
              hidden
              aria-label={uiText("profile.photo")}
              accept="image/jpeg,image/png,image/webp"
              disabled={photo.isPending}
              onChange={(event) => {
                const file = event.currentTarget.files?.[0];
                event.currentTarget.value = "";
                if (file) save(file);
              }}
            />
            <Button
              type="button"
              size="sm"
              disabled={photo.isPending}
              onClick={() => picker.current?.click()}
            >
              {action}
            </Button>
            {user.avatar_version && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={photo.isPending}
                onClick={() => save(null)}
              >
                {uiText("profile.remove")}
              </Button>
            )}
          </div>
          <p className="text-xs text-muted-foreground">{uiText("profile.hint")}</p>
          {photo.isError && (
            <p role="alert" className="text-sm text-destructive">
              {invalid ? uiText("profile.invalid") : uiText("profile.failed")}
            </p>
          )}
        </div>
      </div>
    </SettingsCard>
  );
}
