import { ChevronLeft, List, Search, X, type LucideIcon } from "lucide-react";
import { useId, useState } from "react";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Drawer } from "@/components/ui/drawer";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

export interface SettingsNavSection {
  id: string;
  label: string;
  icon: LucideIcon;
}

export interface SettingsNavGroup {
  id: string;
  label: string;
  sections: SettingsNavSection[];
}

interface SettingsNavProps {
  groups: SettingsNavGroup[];
  active: string;
  onChange: (id: string) => void;
  account?: { name: string; role: string };
  onBack?: () => void;
  className?: string;
}

/** Keep the same searchable, permission-filtered sections within reach on a small screen. */
export function SettingsSectionsDrawer({
  groups,
  active,
  onChange,
}: Pick<SettingsNavProps, "groups" | "active" | "onChange">) {
  useUiLocale();
  const [open, setOpen] = useState(false);
  const label = uiText("Settings sections");
  return (
    <>
      <Button
        variant="outline"
        size="icon"
        className="size-11 shrink-0"
        aria-label={label}
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen(true)}
      >
        <List className="size-4" aria-hidden />
      </Button>
      <Drawer
        open={open}
        onClose={() => setOpen(false)}
        side="left"
        ariaLabel={label}
        className="flex w-80 max-w-[calc(100vw-32px)] flex-col border-r border-border bg-card p-3 pb-safe"
      >
        <div className="mb-3 flex items-center justify-between pl-2">
          <h2 className="text-sm font-semibold">{label}</h2>
          <Button
            variant="ghost"
            size="icon"
            aria-label={uiText("Close")}
            onClick={() => setOpen(false)}
          >
            <X className="size-4" aria-hidden />
          </Button>
        </div>
        <SettingsNav
          groups={groups}
          active={active}
          className="flex flex-1 [&_.settings-nav-options_button]:min-h-11"
          onChange={(id) => {
            setOpen(false);
            onChange(id);
          }}
        />
      </Drawer>
    </>
  );
}

function searchText(value: string) {
  return value.trim().toLowerCase().normalize("NFD").replace(/\p{M}/gu, "");
}

export function SettingsNav({
  groups,
  active,
  onChange,
  account,
  onBack,
  className,
}: SettingsNavProps) {
  useUiLocale();
  const [query, setQuery] = useState("");
  const searchId = useId();
  const needle = searchText(query);
  const filtered = groups
    .map((group) => ({
      ...group,
      sections: needle
        ? group.sections.filter((section) => searchText(section.label).includes(needle))
        : group.sections,
    }))
    .filter((group) => group.sections.length > 0);
  const first = filtered[0]?.sections[0];

  return (
    <nav
      aria-label={uiText("Settings sections")}
      className={cn("hidden min-h-0 flex-col @min-[56rem]/page:flex", className)}
    >
      <div className="mb-3 shrink-0 space-y-3">
        {onBack && (
          <button
            type="button"
            onClick={onBack}
            className="flex h-8 w-full items-center gap-1.5 rounded-md px-2 text-left text-sm text-muted-foreground transition-[color,background-color] duration-press hover:bg-popover-hover hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <ChevronLeft className="size-4 shrink-0" aria-hidden />
            {uiText("Back to library")}
          </button>
        )}
        {account && (
          <div className="flex items-center gap-2.5 px-2">
            <span
              aria-hidden
              className="flex size-7 shrink-0 items-center justify-center rounded-full bg-foreground/10 text-xs font-semibold uppercase text-foreground"
            >
              {account.name.slice(0, 1)}
            </span>
            <span className="min-w-0 leading-tight">
              <span className="block truncate text-sm font-semibold text-foreground">
                {account.name}
              </span>
              <span className="block truncate text-sm text-muted-foreground">{account.role}</span>
            </span>
          </div>
        )}
        <div className="relative">
          <label htmlFor={searchId} className="sr-only">
            {uiText("Search settings")}
          </label>
          <Search
            aria-hidden
            className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground"
          />
          <Input
            id={searchId}
            type="search"
            value={query}
            placeholder={uiText("Search settings")}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && first && !event.nativeEvent.isComposing) {
                // Closing the drawer restores the trigger before the native
                // Enter action runs. Don't activate that button a second time.
                event.preventDefault();
                onChange(first.id);
                setQuery("");
              }
            }}
            className="h-8 rounded-md pl-8 text-sm"
          />
        </div>
      </div>
      <div className="settings-nav-options">
        {filtered.length === 0 && (
          <p className="px-2 py-3 text-sm text-muted-foreground">{uiText("No settings match")}</p>
        )}
        {filtered.map((group) => (
          <div key={group.id} className="px-1 py-2">
            <p className="px-2 pb-1 font-mono text-2xs font-medium uppercase tracking-wider text-muted-foreground">
              {group.label}
            </p>
            {group.sections.map((section) => {
              const Icon = section.icon;
              const isActive = section.id === active;
              return (
                <button
                  key={section.id}
                  type="button"
                  aria-current={isActive ? "page" : undefined}
                  onClick={() => onChange(section.id)}
                  className={cn(
                    "flex h-8 w-full items-center gap-2.5 rounded-md px-2.5 text-left text-sm transition-[color,background-color,transform] duration-press active:scale-[0.98] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset",
                    isActive
                      ? "bg-accent text-accent-foreground"
                      : "text-muted-foreground hover:bg-popover-hover hover:text-foreground",
                  )}
                >
                  <Icon className="size-4 shrink-0" aria-hidden />
                  <span className="truncate" title={section.label}>
                    {section.label}
                  </span>
                </button>
              );
            })}
          </div>
        ))}
      </div>
    </nav>
  );
}
