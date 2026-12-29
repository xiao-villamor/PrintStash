import { Check, ChevronDown, ChevronRight, Languages } from "lucide-react";
import { useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { useI18n } from "@/lib/i18n";
import { localeDefinitions, SUPPORTED_LOCALES, type Locale } from "@/lib/locale";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";

export function LocaleToggle({
  variant = "icon",
  onChoose,
}: {
  variant?: "icon" | "field" | "submenu";
  onChoose?: (locale: Locale) => void;
}) {
  const { locale, setLocale, t } = useI18n();
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const submenu = variant === "submenu";
  const label = t("locale.label");
  const current = localeDefinitions[locale];

  return (
    <DropdownMenu
      open={open}
      onOpenChange={setOpen}
      aria-label={label}
      submenu={submenu}
      portal={variant !== "icon"}
      align={submenu ? "start" : "end"}
      className={submenu ? "w-full" : variant === "field" ? "justify-self-end" : undefined}
      contentClassName={cn(
        "min-w-40 border border-border bg-popover p-1 text-popover-foreground shadow-lg",
        submenu &&
          "[@media(max-height:25rem)]:grid [@media(max-height:25rem)]:w-64 [@media(max-height:25rem)]:grid-cols-2",
      )}
      trigger={
        <Button
          ref={triggerRef}
          type="button"
          variant={variant === "field" ? "outline" : "ghost"}
          size={variant === "icon" ? "icon" : "sm"}
          role={submenu ? "menuitem" : undefined}
          className={submenu ? "min-h-9 w-full justify-start gap-2.5 px-2.5 text-field" : undefined}
          onClick={() => setOpen(!open)}
          aria-label={`${label}: ${current.name}`}
          title={variant === "icon" ? `${label}: ${current.name}` : undefined}
          aria-haspopup="menu"
          aria-expanded={open}
          data-menu-trigger
        >
          {variant !== "field" && <Languages className="size-4 shrink-0" aria-hidden />}
          {submenu && <span className="min-w-0 flex-1 text-start">{label}</span>}
          {variant !== "icon" && (
            <span
              lang={locale}
              dir={current.direction}
              className={cn(submenu && "text-muted-foreground")}
            >
              {current.name}
            </span>
          )}
          {submenu && (
            <ChevronRight
              className="size-4 shrink-0 text-muted-foreground rtl:rotate-180"
              aria-hidden
            />
          )}
          {variant === "field" && (
            <ChevronDown className="size-4 text-muted-foreground" aria-hidden />
          )}
        </Button>
      }
    >
      {SUPPORTED_LOCALES.map((option) => (
        <button
          key={option}
          type="button"
          role="menuitemradio"
          aria-checked={option === locale}
          lang={option}
          dir={localeDefinitions[option].direction}
          className={cn(
            "flex w-full items-center justify-between gap-3 rounded-sm px-3 py-2 text-start text-sm transition-[color,background-color,transform] duration-press active:scale-[0.98] hover:bg-popover-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring max-md:min-h-11 pointer-coarse:min-h-11",
            option === locale && "bg-accent text-accent-foreground",
          )}
          onClick={() => {
            setLocale(option);
            onChoose?.(option);
            setOpen(false);
            triggerRef.current?.focus();
          }}
        >
          <span>{localeDefinitions[option].name}</span>
          {option === locale && <Check className="h-4 w-4 shrink-0" aria-hidden />}
        </button>
      ))}
    </DropdownMenu>
  );
}
