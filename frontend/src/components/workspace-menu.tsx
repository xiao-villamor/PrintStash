"use client";

import { useCollectionsPane } from "@/lib/collections-pane-context";

import {
  BarChart3,
  ExternalLink,
  Keyboard,
  Layers,
  LogOut,
  Monitor,
  Moon,
  Sun,
  X,
  type LucideIcon,
  Settings,
  FileSliders,
  Star,
  Trash2,
} from "lucide-react";
import { useI18n, useUiLocale } from "@/lib/i18n";
import { useRouter, useSearchParams } from "@/lib/navigation";
import { APP_VERSION } from "@/lib/app-version";
import { cn } from "@/lib/utils";
import { uiText } from "@/lib/locale";
import { useThemeMode, setThemeMode, type ThemeMode } from "@/lib/theme";
import { openKeyboardShortcuts } from "@/lib/keyboard-commands";
import { WorkspaceMcpMenu } from "@/components/workspace-mcp-menu";
import { FilamentSpool } from "@/components/ui/filament-spool";
import { LocaleToggle } from "@/components/locale-toggle";

export function WorkspaceMenu({
  pathname,
  username,
  userId,
  printersInQuickAccess,
  isAdmin,
  onNavigate,
  onLogout,
  mobile = false,
}: {
  pathname: string;
  username: string;
  userId: number | null;
  printersInQuickAccess: boolean;
  isAdmin: boolean;
  onNavigate: () => void;
  onLogout: () => void;
  mobile?: boolean;
}) {
  useUiLocale();
  const { t } = useI18n();
  const theme = useThemeMode();
  const router = useRouter();
  const searchParams = useSearchParams();
  const pane = useCollectionsPane();
  const themeOptions: { mode: ThemeMode; text: string; icon: LucideIcon }[] = [
    { mode: "light", text: uiText("Light"), icon: Sun },
    { mode: "dark", text: uiText("Dark"), icon: Moon },
    { mode: "system", text: uiText("System"), icon: Monitor },
  ];
  const favorites = { href: "/?favorites=true", text: uiText("Favorites"), icon: Star };
  const profiles = { href: "/profiles", text: t("nav.profiles"), icon: FileSliders };
  const similar = { href: "/library/similar", text: t("similarity.title"), icon: Layers };
  const trash = { href: "/settings?section=trash", text: uiText("settings.trash"), icon: Trash2 };
  const statistics = { href: "/statistics", text: t("nav.statistics"), icon: BarChart3 };
  const settings = { href: "/settings", text: t("nav.settings"), icon: Settings };
  const materials = { href: "/materials", text: t("nav.materials"), icon: FilamentSpool };
  const items = mobile
    ? [
        ...(isAdmin ? [materials] : []),
        ...(printersInQuickAccess ? [profiles] : []),
        ...(isAdmin ? [statistics] : []),
        favorites,
        similar,
        settings,
      ]
    : [
        ...(printersInQuickAccess
          ? []
          : [favorites, profiles, similar, ...(isAdmin ? [trash] : [])]),
        ...(isAdmin ? [statistics] : []),
        settings,
      ];

  function destination(item: typeof settings, tile: boolean) {
    const target = new URL(item.href, window.location.origin);
    const dedicatedTrash = searchParams.get("section") === "trash";
    const active =
      pathname === target.pathname &&
      (target.search
        ? [...target.searchParams].every(([key, value]) => searchParams.get(key) === value) &&
          (!target.searchParams.has("section") || dedicatedTrash)
        : item.href !== "/settings" || !dedicatedTrash);
    return (
      <a
        key={item.href}
        href={item.href}
        role="menuitem"
        aria-current={active ? "page" : undefined}
        onClick={(event) => {
          if (
            event.defaultPrevented ||
            event.button !== 0 ||
            event.metaKey ||
            event.ctrlKey ||
            event.shiftKey ||
            event.altKey
          )
            return;
          event.preventDefault();
          if (item.href === "/settings") pane?.dismissTool();
          onNavigate();
          if (item.href !== "/settings" || !active) router.push(item.href);
        }}
        className={cn(
          "flex min-w-0 items-center rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring",
          tile
            ? "workspace-tile flex-col justify-center gap-1.5 bg-muted px-1 py-2 text-center text-field font-medium leading-4 active:bg-accent"
            : "min-h-9 gap-2.5 px-2.5 text-field hover:bg-muted focus-visible:bg-muted",
          active ? "bg-accent text-accent-foreground" : "text-foreground",
          tile && !active && "hover:ring-1 hover:ring-inset hover:ring-input",
          tile && active && "font-semibold ring-1 ring-inset ring-muted-foreground",
        )}
      >
        <item.icon
          className={cn("shrink-0", tile ? "size-5.5" : "size-4 text-muted-foreground")}
          strokeWidth={tile ? (active ? 2 : 1.75) : 1.6}
          aria-hidden
        />
        <span className={tile ? "text-balance" : "flex-1"}>{item.text}</span>
      </a>
    );
  }

  return (
    <div
      className={cn(
        "workspace-menu",
        mobile
          ? "px-4 pt-3 pb-2"
          : "w-max min-w-65 max-w-85 rounded-lg border border-border bg-popover p-1.5 text-popover-foreground shadow-xl",
      )}
    >
      <div
        className={cn(
          "flex items-center",
          mobile
            ? "workspace-identity gap-3 pb-3"
            : "mb-1 gap-2.5 border-b border-border px-2 pb-2.5 pt-2",
        )}
      >
        <span
          aria-hidden
          className={cn(
            "flex shrink-0 items-center justify-center rounded-full border border-input bg-accent font-semibold text-accent-foreground",
            mobile ? "size-10 text-base" : "size-7 text-xs",
          )}
        >
          {username.charAt(0).toUpperCase()}
        </span>
        <div className="min-w-0">
          <p
            className={cn("truncate font-semibold", mobile ? "text-base" : "text-field")}
            title={username}
          >
            {username}
          </p>
          <p className="text-xs text-muted-foreground">
            {isAdmin ? uiText("Administrator") : uiText("Member")}{" "}
            {uiText("· v{value1}", { value1: APP_VERSION })}
          </p>
        </div>
        {mobile && (
          <button
            type="button"
            role="menuitem"
            aria-label={uiText("Close")}
            onClick={onNavigate}
            className="ms-auto flex size-11 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
          >
            <X className="size-5" aria-hidden />
          </button>
        )}
      </div>
      <div
        className={
          mobile
            ? cn(
                "workspace-destinations mb-4 grid gap-2",
                items.length === 4 ? "grid-cols-2" : "grid-cols-3",
              )
            : undefined
        }
      >
        {items.map((item) => destination(item, mobile))}
      </div>
      {!mobile && <div role="separator" className="mx-0.5 my-1 border-t border-border" />}
      <div
        role="group"
        aria-label={uiText("Theme")}
        className={
          mobile
            ? "workspace-theme mb-1"
            : "flex min-h-10 items-center justify-between gap-3 pl-2.5 pr-1"
        }
      >
        {!mobile && <span className="text-field">{uiText("Theme")}</span>}
        <div
          className={cn(
            "gap-0.5 rounded-md bg-muted",
            mobile ? "grid grid-cols-3 p-0.5" : "flex p-0.5",
          )}
        >
          {themeOptions.map(({ mode, text, icon: Icon }) => (
            <button
              key={mode}
              type="button"
              role="menuitemradio"
              aria-checked={theme === mode}
              onClick={() => setThemeMode(mode)}
              className={cn(
                "rounded-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring",
                mobile
                  ? "flex min-h-11 items-center justify-center gap-1.5 text-field"
                  : "h-6.5 px-2.5 text-xs",
                theme === mode
                  ? "bg-card text-foreground shadow-sm"
                  : "text-muted-foreground hover:bg-card",
              )}
            >
              {mobile && <Icon aria-hidden className="size-4 shrink-0" />}
              {text}
            </button>
          ))}
        </div>
      </div>
      <LocaleToggle variant="submenu" />
      <div role="separator" className="mx-0.5 my-1 border-t border-border" />
      <div className={mobile ? "workspace-tools grid grid-cols-2" : undefined}>
        {mobile && isAdmin && destination(trash, false)}
        {userId !== null && <WorkspaceMcpMenu userId={userId} onNavigate={onNavigate} />}
        <a
          href="https://www.printstash.org/docs/"
          role="menuitem"
          target="_blank"
          rel="noopener noreferrer"
          onClick={onNavigate}
          className="flex min-h-9 items-center gap-2.5 rounded-md px-2.5 text-field hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
        >
          <ExternalLink className="h-4 w-4 text-muted-foreground" strokeWidth={1.6} aria-hidden />
          <span className="flex-1">{uiText("Docs")}</span>
          {!mobile && (
            <small className="text-xs text-muted-foreground">{uiText("printstash.org")}</small>
          )}
        </a>
        {mobile && (
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              onNavigate();
              openKeyboardShortcuts();
            }}
            className="flex min-h-9 w-full items-center gap-2.5 rounded-md px-2.5 text-left text-field hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
          >
            <Keyboard className="h-4 w-4 text-muted-foreground" strokeWidth={1.6} aria-hidden />
            {uiText("Keyboard shortcuts")}
          </button>
        )}
      </div>
      <div role="separator" className="mx-0.5 my-1 border-t border-border" />
      <button
        type="button"
        role="menuitem"
        onClick={onLogout}
        className="flex min-h-9 w-full items-center gap-2.5 rounded-md px-2.5 text-left text-field hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
      >
        <LogOut className="h-4 w-4 text-muted-foreground" strokeWidth={1.6} aria-hidden />
        {t("nav.logOut")}
      </button>
    </div>
  );
}
