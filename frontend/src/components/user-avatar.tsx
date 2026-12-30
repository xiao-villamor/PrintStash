import { useAuthenticatedAssetUrl } from "@/lib/use-authenticated-asset-url";
import { cn } from "@/lib/utils";
import type { StoredUser } from "@/lib/auth-store";

export function UserAvatar({
  user,
  className,
}: {
  user: Pick<StoredUser, "id" | "username" | "avatar_version">;
  className?: string;
}) {
  const photo = useAuthenticatedAssetUrl(
    user.avatar_version
      ? `/api/v1/auth/avatars/${user.id}/${encodeURIComponent(user.avatar_version)}`
      : null,
  );
  return (
    <span
      aria-hidden
      className={cn(
        "flex size-8 shrink-0 items-center justify-center overflow-hidden rounded-full bg-foreground/10 text-sm font-semibold uppercase",
        className,
      )}
    >
      {photo ? (
        <img src={photo} alt="" className="size-full object-cover" />
      ) : (
        user.username.charAt(0).toUpperCase()
      )}
    </span>
  );
}
