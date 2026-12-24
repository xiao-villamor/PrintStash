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
  /** Other words for what this section holds; search answers to them too. */
  keywords: readonly string[];
}

export interface SettingsNavGroup {
  id: string;
  label: string;
  sections: SettingsNavSection[];
}

/** A setting that lives on another page, offered only as a search result. */
export interface SettingsNavShortcut {
  id: string;
  label: string;
  place: string;
  icon: LucideIcon;
  keywords: readonly string[];
  onOpen: () => void;
}

interface SettingsNavProps {
  groups: SettingsNavGroup[];
  shortcuts?: readonly SettingsNavShortcut[];
  active: string;
  onChange: (id: string) => void;
  account?: { name: string; role: string };
  onBack?: () => void;
  className?: string;
}

/** Keep the same searchable, permission-filtered sections within reach on a small screen. */
export function SettingsSectionsDrawer({
  groups,
  shortcuts,
  active,
  onChange,
}: Pick<SettingsNavProps, "groups" | "shortcuts" | "active" | "onChange">) {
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
          shortcuts={shortcuts?.map((shortcut) => ({
            ...shortcut,
            onOpen: () => {
              setOpen(false);
              shortcut.onOpen();
            },
          }))}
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

/** Why a section answers a search: its name, or the keyword to show beside it. */
function matchOf(needle: string, label: string, keywords: readonly string[]) {
  if (searchText(label).includes(needle)) return { found: true, keyword: null };
  const keyword = keywords.find((word) => searchText(word).includes(needle)) ?? null;
  return { found: keyword !== null, keyword };
}

const navItemClass =
  "flex h-8 w-full items-center gap-2.5 rounded-md px-2.5 text-left text-sm transition-[color,background-color,transform] duration-press active:scale-[0.98] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset";

function NavItemText({ label, aside }: { label: string; aside: string | null }) {
  return (
    <>
      <span className={cn("truncate", aside && "shrink-0")} title={label}>
        {label}
      </span>
      {aside && (
        <span className="ms-auto min-w-0 truncate text-xs text-muted-foreground">{aside}</span>
      )}
    </>
  );
}

export function SettingsNav({
  groups,
  shortcuts = [],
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
      sections: group.sections.flatMap((section) => {
        const match = matchOf(needle, section.label, section.keywords);
        return match.found ? [{ ...section, keyword: match.keyword }] : [];
      }),
    }))
    .filter((group) => group.sections.length > 0);
  const elsewhere = needle
    ? shortcuts.filter((shortcut) => matchOf(needle, shortcut.label, shortcut.keywords).found)
    : [];
  const sections = filtered.flatMap((group) => group.sections);
  // A section named like the search wins over one that only mentions it.
  const best = sections.find((section) => section.keyword === null) ?? sections[0];
  const openFirst = best ? () => onChange(best.id) : elsewhere[0]?.onOpen;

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
              if (event.key === "Enter" && openFirst && !event.nativeEvent.isComposing) {
                // Closing the drawer restores the trigger before the native
                // Enter action runs. Don't activate that button a second time.
                event.preventDefault();
                openFirst();
                setQuery("");
              }
            }}
            className="h-8 rounded-md pl-8 text-sm"
          />
        </div>
      </div>
      <div className="settings-nav-options">
        {filtered.length === 0 && elsewhere.length === 0 && (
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
                    navItemClass,
                    isActive
                      ? "bg-accent text-accent-foreground"
                      : "text-muted-foreground hover:bg-popover-hover hover:text-foreground",
                  )}
                >
                  <Icon className="size-4 shrink-0" aria-hidden />
                  <NavItemText label={section.label} aside={section.keyword} />
                </button>
              );
            })}
          </div>
        ))}
        {elsewhere.length > 0 && (
          <div className="px-1 py-2">
            <p className="px-2 pb-1 font-mono text-2xs font-medium uppercase tracking-wider text-muted-foreground">
              {uiText("Elsewhere")}
            </p>
            {elsewhere.map((shortcut) => {
              const Icon = shortcut.icon;
              return (
                <button
                  key={shortcut.id}
                  type="button"
                  onClick={shortcut.onOpen}
                  className={cn(
                    navItemClass,
                    "text-muted-foreground hover:bg-popover-hover hover:text-foreground",
                  )}
                >
                  <Icon className="size-4 shrink-0" aria-hidden />
                  <NavItemText label={shortcut.label} aside={shortcut.place} />
                </button>
              );
            })}
          </div>
        )}
      </div>
    </nav>
  );
}
