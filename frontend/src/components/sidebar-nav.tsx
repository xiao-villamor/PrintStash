"use client";

import {
  BarChart3,
  Bookmark,
  FolderClosed,
  House,
  Inbox,
  Keyboard,
  LogIn,
  MessageSquareText,
  Search,
  FileSliders,
  Trash2,
  type LucideIcon,
} from "lucide-react";
import { Printer3D } from "@/components/ui/printer-3d";
import { FilamentSpool } from "@/components/ui/filament-spool";
import { useState } from "react";

import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { BrandMark } from "@/components/brand-mark";
import { WorkspaceMenu } from "@/components/workspace-menu";
import { useAuth } from "@/lib/auth-context";
import { useI18n, useUiLocale, type MessageKey } from "@/lib/i18n";
import { useLibraryStartup } from "@/lib/library-startup-context";
import {
  useExplicitLibraryHref,
  useWorkshopLibraryReturn,
} from "@/features/workshop-home/library-navigation";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import { useNavigationShell, useWorkspaceTrigger } from "@/lib/navigation-shell";
import { useInboxCount } from "@/lib/queries/inbox";
import { usePrintRequestSummary } from "@/lib/queries/print-request-summary";
import { openKeyboardShortcuts } from "@/lib/keyboard-commands";
import { useCollectionsPane } from "@/lib/collections-pane-context";

type RailDestination =
  | "home"
  | "library"
  | "search"
  | "inbox"
  | "requests"
  | "printers"
  | "statistics"
  | "materials"
  | "profiles"
  | "trash";
type NavItem = {
  id: RailDestination;
  href: string;
  labelKey: MessageKey;
  icon: LucideIcon;
  adminOnly?: boolean;
};

const mainItems: NavItem[] = [
  { id: "home", href: "/home", labelKey: "workshop.home", icon: House },
  { id: "library", href: "/", labelKey: "Library", icon: FolderClosed },
  { id: "search", href: "/search", labelKey: "Search", icon: Search },
  { id: "inbox", href: "/inbox", labelKey: "nav.inbox", icon: Inbox },
];

const requestsItem: NavItem = {
  id: "requests",
  href: "/requests",
  labelKey: "requests.title",
  icon: MessageSquareText,
};

const utilityItems: NavItem[] = [
  { id: "printers", href: "/printers", labelKey: "nav.printers", icon: Printer3D, adminOnly: true },
  {
    id: "statistics",
    href: "/statistics",
    labelKey: "nav.statistics",
    icon: BarChart3,
    adminOnly: true,
  },
  {
    id: "materials",
    href: "/materials",
    labelKey: "nav.materials",
    icon: FilamentSpool,
    adminOnly: true,
  },
  { id: "profiles", href: "/profiles", labelKey: "nav.profiles", icon: FileSliders },
  {
    id: "trash",
    href: "/settings?section=trash",
    labelKey: "settings.trash",
    icon: Trash2,
    adminOnly: true,
  },
];

/** Compact desktop navigation; the mobile navigation owns the same destinations on phones. */
export function SidebarNav({ canBrowsePrinters = false }: { canBrowsePrinters?: boolean } = {}) {
  useUiLocale();
  const pathname = usePathname();
  const params = useSearchParams();
  const router = useRouter();
  const { user, logout } = useAuth();
  const { t } = useI18n();
  const startup = useLibraryStartup();
  const pane = useCollectionsPane();
  const { requestSavedViews, savedViewsMenu, savedViewsAvailable, attachSavedViews } =
    useNavigationShell();
  const savedViewsOpen = savedViewsMenu !== null;
  const inbox = useInboxCount(pathname !== "/home" && user !== null && startup.canLoad("inbox"));
  const pendingCount = user && pathname !== "/home" ? (inbox.data ?? 0) : 0;
  const requests = usePrintRequestSummary(user !== null && startup.canLoad("inbox"));
  const badges = new Map<RailDestination, number>([
    ["inbox", pendingCount],
    ["requests", user ? (requests.data?.open ?? 0) : 0],
  ]);
  const homeHref = useWorkshopLibraryReturn();
  const libraryHref = useExplicitLibraryHref();
  const [accountOpen, setAccountOpen] = useState(false);
  const { ref: accountTriggerRef, onOpenChange: onAccountChange } = useWorkspaceTrigger(
    "rail",
    setAccountOpen,
  );

  async function handleLogout() {
    await logout();
    setAccountOpen(false);
    router.push("/login");
  }

  function isActive(id: RailDestination) {
    switch (id) {
      case "home":
        return pathname === "/home";
      case "library":
        if (pane?.open) return pane.mode === "collections" && !savedViewsOpen;
        return (
          !savedViewsOpen &&
          (pathname === "/" || /^\/(models|multipart-models|documents)\//.test(pathname))
        );
      case "search":
        if (pane?.open) return pane.mode === "search";
        return pathname.startsWith("/search");
      case "inbox":
        if (pane?.open && pane.mode === "pending") return true;
        return pathname.startsWith("/inbox");
      case "requests":
        return pathname.startsWith("/requests");
      case "printers":
        return pathname.startsWith("/printers");
      case "statistics":
        return pathname.startsWith("/statistics");
      case "materials":
        return pathname === "/materials" || pathname === "/materials/";
      case "profiles":
        return pathname.startsWith("/profiles");
      case "trash":
        return pathname === "/settings" && params.get("section") === "trash";
    }
  }

  const railClass = (active: boolean) =>
    `relative flex h-10 w-10 shrink-0 items-center justify-center rounded-md transition-colors duration-press focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring ${
      active
        ? "bg-accent text-accent-foreground before:absolute before:-left-1.5 before:bottom-[9px] before:top-[9px] before:w-[3px] before:bg-primary"
        : "text-muted-foreground hover:bg-foreground/[0.05] hover:text-foreground"
    }`;

  function itemLink(item: NavItem) {
    if (item.adminOnly && !user?.is_superuser && !(item.id === "printers" && canBrowsePrinters))
      return null;
    const href = item.id === "library" ? libraryHref : item.href;
    const label = t(item.labelKey);
    const active = isActive(item.id);
    const count = badges.get(item.id) ?? 0;
    return (
      <a
        key={item.id}
        href={href}
        title={label}
        aria-current={
          item.id === "search"
            ? pathname === "/search"
              ? "page"
              : undefined
            : active && item.id !== "library" && item.id !== "inbox"
              ? "page"
              : undefined
        }
        aria-expanded={
          item.id === "library" || item.id === "inbox" || item.id === "search"
            ? active && pane?.open
            : undefined
        }
        aria-controls={
          item.id === "library" || item.id === "inbox" || item.id === "search"
            ? "collections-pane"
            : undefined
        }
        className={railClass(active)}
        onClick={(event) => {
          const target = event.currentTarget.getAttribute("target");
          if (
            event.defaultPrevented ||
            event.button !== 0 ||
            event.metaKey ||
            event.ctrlKey ||
            event.shiftKey ||
            event.altKey ||
            (target && target !== "_self") ||
            event.currentTarget.hasAttribute("download")
          )
            return;
          event.preventDefault();
          if (pathname === "/home") {
            router.push(href);
            return;
          }
          if (item.id === "search") {
            if (pane) pane.showSearch();
            else router.push("/");
            return;
          }
          if (pane && (item.id === "library" || item.id === "inbox")) {
            const mode = item.id === "library" ? "collections" : "pending";
            if (pane.open && pane.mode === mode) pane.toggle();
            else if (mode === "collections") pane.showCollections();
            else pane.showPending();
            return;
          }
          router.push(href);
        }}
      >
        <item.icon className="h-5 w-5" aria-hidden />
        <span className="sr-only">{label}</span>
        {count > 0 && (
          <span className="absolute right-[3px] top-[3px] min-w-[18px] rounded-full bg-secondary px-1 text-center font-mono text-xs font-semibold leading-[18px] text-secondary-foreground">
            {count > 99 ? "99+" : count}
          </span>
        )}
      </a>
    );
  }

  return (
    <>
      <nav
        aria-label={uiText("Navigation")}
        className="hidden h-full w-rail shrink-0 flex-col items-center gap-1 overflow-y-auto overscroll-contain border-r border-border bg-rail py-2.5 [scrollbar-width:none] md:flex"
      >
        <Link
          href={homeHref}
          aria-label="PrintStash"
          className="mb-2.5 shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
        >
          <BrandMark className="size-7.5" />
        </Link>
        <div className="flex grow flex-col items-center gap-1">
          {mainItems.map(itemLink)}
          {user && requests.data?.visible && itemLink(requestsItem)}
          <div ref={attachSavedViews}>
            {!savedViewsAvailable && (
              <button
                type="button"
                title={uiText("Saved views")}
                aria-label={uiText("Saved views")}
                aria-pressed={savedViewsOpen}
                className={railClass(savedViewsOpen)}
                onClick={() => {
                  if (pane) {
                    if (pane.open && pane.mode === "views") pane.toggle();
                    else pane.showSavedViews();
                  } else {
                    requestSavedViews();
                    const next = new URLSearchParams(pathname === "/" ? params : "");
                    next.delete("c");
                    next.delete("cid");
                    next.delete("scope");
                    router.push(next.size ? `/?${next}` : "/");
                  }
                }}
              >
                <Bookmark className="h-5 w-5" aria-hidden />
              </button>
            )}
          </div>
        </div>
        <div className="flex shrink-0 flex-col items-center gap-1">
          {utilityItems.map(itemLink)}
          <button
            type="button"
            title={uiText("Keyboard shortcuts")}
            aria-label={uiText("Keyboard shortcuts")}
            className={`${railClass(false)} max-xl:hidden pointer-coarse:hidden`}
            onClick={openKeyboardShortcuts}
          >
            <Keyboard className="h-5 w-5" aria-hidden />
          </button>
          {user ? (
            <DropdownMenu
              open={accountOpen}
              onOpenChange={onAccountChange}
              align="start"
              role="menu"
              portal
              contentClassName="desktop-workspace-popover"
              trigger={
                <button
                  ref={accountTriggerRef}
                  type="button"
                  data-menu-trigger
                  aria-label={t("nav.myWorkspace")}
                  aria-haspopup="menu"
                  aria-expanded={accountOpen}
                  onClick={() => setAccountOpen((open) => !open)}
                  className="mt-1 flex h-10 w-10 items-center justify-center rounded-md hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                >
                  <span className="flex h-7 w-7 items-center justify-center rounded-full border border-input bg-accent text-xs font-semibold text-accent-foreground">
                    {user.username.charAt(0).toUpperCase()}
                    <span className="sr-only">{user.username}</span>
                  </span>
                </button>
              }
            >
              <WorkspaceMenu
                pathname={pathname}
                username={user.username}
                userId={user.id}
                printersInQuickAccess
                isAdmin={user.is_superuser}
                onNavigate={() => setAccountOpen(false)}
                onLogout={handleLogout}
              />
            </DropdownMenu>
          ) : (
            <Link
              href="/login"
              title={t("nav.signIn")}
              aria-label={t("nav.signIn")}
              className={railClass(false)}
            >
              <LogIn className="h-5 w-5" aria-hidden />
            </Link>
          )}
        </div>
      </nav>
    </>
  );
}
