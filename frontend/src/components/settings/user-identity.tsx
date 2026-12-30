import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { UserRead } from "@/types";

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
