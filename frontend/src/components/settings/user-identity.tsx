import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { UserRead } from "@/types";

export function UserAvatar({ name, large = false }: { name: string; large?: boolean }) {
  return (
    <span
      aria-hidden
      className={cn(
        "flex shrink-0 items-center justify-center rounded-full bg-foreground/10 font-semibold uppercase",
        large ? "size-12 text-lg" : "size-8 text-sm",
      )}
    >
      {name.slice(0, 1)}
    </span>
  );
}

export function UserStatus({ row }: { row: UserRead }) {
  useUiLocale();
  return (
    <span className="inline-flex items-center gap-2 text-sm">
      <span
        aria-hidden
        className={cn(
          "size-1.5 shrink-0 rounded-full",
          !row.is_active
            ? "bg-destructive"
            : row.is_superuser
              ? "bg-primary"
              : "bg-muted-foreground",
        )}
      />
      {!row.is_active ? uiText("Disabled") : row.is_superuser ? uiText("Admin") : uiText("Member")}
    </span>
  );
}
