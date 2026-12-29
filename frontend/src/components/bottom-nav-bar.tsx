"use client";

import { useCollectionsPane } from "@/lib/collections-pane-context";
import { useState } from "react";
import {
  FolderClosed,
  House,
  Inbox,
  MoreHorizontal,
  FileSliders,
  type LucideIcon,
} from "lucide-react";
import { Printer3D } from "@/components/ui/printer-3d";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { WorkspaceMenu } from "@/components/workspace-menu";
import { usePathname, useRouter } from "@/lib/navigation";
import { useWorkspaceTrigger } from "@/lib/navigation-shell";
import { useAuth } from "@/lib/auth-context";
import { useI18n, type MessageKey } from "@/lib/i18n";
import { useLibraryStartup } from "@/lib/library-startup-context";
import { useExplicitLibraryHref } from "@/features/workshop-home/library-navigation";
import { useInboxCount } from "@/lib/queries/inbox";
import { useMediaQuery } from "@/lib/use-media-query";

type NavItem = { href: string; labelKey: MessageKey; icon: LucideIcon };

const itemClass =
  "group flex min-w-0 w-full flex-col items-center justify-center gap-0.5 rounded-md tracking-tight focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring";

function BottomNavLabel({
  icon: Icon,
  label,
  selected,
  count,
}: {
  icon: LucideIcon;
  label: string;
  selected: boolean;
  count?: number;
}) {
  return (
    <>
      <span
        className={`relative flex h-7 w-12 items-center justify-center rounded-lg ${selected ? "bg-accent text-accent-foreground" : "text-muted-foreground group-hover:bg-muted"}`}
      >
        <Icon className="size-5.5" strokeWidth={selected ? 2 : 1.75} aria-hidden />
        {count !== undefined && count > 0 && (
          <span className="absolute -top-1 left-[calc(50%+4px)] min-w-4 rounded-full bg-secondary px-1 font-mono text-3xs leading-4 tracking-normal text-secondary-foreground">
            {count > 99 ? "99+" : count}
          </span>
        )}
      </span>
      <span
        className={`text-center leading-3.5 ${selected ? "font-semibold text-foreground" : "font-medium text-muted-foreground"}`}
      >
        {label}
      </span>
    </>
  );
}

export function BottomNavBar({ canBrowsePrinters = false }: { canBrowsePrinters?: boolean } = {}) {
  const { t } = useI18n();
  const pathname = usePathname();
  const libraryHref = useExplicitLibraryHref();
  const router = useRouter();
  const pane = useCollectionsPane();
  const { user, logout } = useAuth();
  const startup = useLibraryStartup();
  const inbox = useInboxCount(pathname !== "/home" && startup.canLoad("inbox"));
  const [openedOnPath, setOpenedOnPath] = useState<string | null>(null);
  const { ref: moreTriggerRef, onOpenChange: onMoreChange } = useWorkspaceTrigger("dock", (open) =>
    setOpenedOnPath(open ? pathname : null),
  );
  const reduceMotion = useMediaQuery("(prefers-reduced-motion: reduce)");
  const moreOpen = openedOnPath === pathname;
  const printersInQuickAccess = Boolean(user?.is_superuser || canBrowsePrinters);
  const tabs: NavItem[] = [
    { href: "/home", labelKey: "workshop.home", icon: House },
    { href: "/", labelKey: "Library", icon: FolderClosed },
    { href: "/inbox", labelKey: "nav.inboxCompact", icon: Inbox },
    printersInQuickAccess
      ? { href: "/printers", labelKey: "nav.printers", icon: Printer3D }
      : { href: "/profiles", labelKey: "nav.profiles", icon: FileSliders },
  ];
  const moreActive = [
    "/requests",
    "/statistics",
    "/materials",
    "/settings",
    ...(printersInQuickAccess ? ["/profiles"] : []),
    "/library/similar",
  ].some((path) => pathname.startsWith(path));
  async function handleLogout() {
    await logout();
    setOpenedOnPath(null);
    router.push("/login");
  }
  return (
    <nav
      aria-label={t("Navigation")}
      className="shell-bottom-nav relative z-nav grid w-full shrink-0 grid-cols-5 bg-card pb-safe text-2xs before:pointer-events-none before:absolute before:inset-x-0 before:top-0 before:border-t before:border-border min-[375px]:text-xs md:hidden"
    >
      {tabs.map((item) => {
        const href = item.href === "/" ? libraryHref : item.href;
        const active =
          item.href === "/"
            ? pathname === "/" ||
              pathname === "/search" ||
              /^\/(models|multipart-models|documents)\//.test(pathname)
            : pathname.startsWith(item.href);
        return (
          <a
            key={item.href}
            href={href}
            aria-current={active ? "page" : undefined}
            className={itemClass}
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
              if (item.href === "/") pane?.showCollections();
              router.push(href);
            }}
          >
            <BottomNavLabel
              icon={item.icon}
              selected={active && !moreOpen}
              label={t(item.labelKey)}
              count={item.href === "/inbox" && pathname !== "/home" ? inbox.data : undefined}
            />
          </a>
        );
      })}
      <DropdownMenu
        open={moreOpen}
        onOpenChange={onMoreChange}
        portal="bottom-sheet"
        animate={!reduceMotion}
        role="menu"
        aria-label={t("nav.more")}
        className="flex min-w-0"
        contentClassName="mobile-workspace-sheet border-t border-border bg-popover text-popover-foreground shadow-xl"
        trigger={
          <button
            ref={moreTriggerRef}
            type="button"
            data-menu-trigger
            aria-label={t("nav.more")}
            aria-expanded={moreOpen}
            aria-haspopup="menu"
            aria-current={moreActive ? "page" : undefined}
            className={itemClass}
            onClick={() => setOpenedOnPath(moreOpen ? null : pathname)}
          >
            <BottomNavLabel
              icon={MoreHorizontal}
              selected={moreActive || moreOpen}
              label={t("nav.more")}
            />
          </button>
        }
      >
        <WorkspaceMenu
          mobile
          pathname={pathname}
          username={user?.username ?? t("nav.account")}
          userId={user?.id ?? null}
          printersInQuickAccess={printersInQuickAccess}
          isAdmin={!!user?.is_superuser}
          onNavigate={() => {
            setOpenedOnPath(null);
            moreTriggerRef.current?.focus();
          }}
          onLogout={handleLogout}
        />
      </DropdownMenu>
    </nav>
  );
}
