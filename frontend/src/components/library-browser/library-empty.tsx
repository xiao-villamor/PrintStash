import { Box, Folder, SearchX, Star, type LucideIcon } from "lucide-react";
import { GettingStartedReminder } from "@/components/getting-started-reminder";
import { LibraryEmptyCollection } from "@/components/library-empty-collection";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import type { LibraryAccess } from "./use-library-access";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryNavigation } from "./use-library-navigation";

type EmptyReason = "favorites" | "filtered" | "collection" | "library";

function emptyReason(address: LibraryAddress, filterCount: number): EmptyReason {
  if (address.favorites && address.collection === null && filterCount === 1) return "favorites";
  if (address.hasActiveFilters) return "filtered";
  return address.collection ? "collection" : "library";
}

const TITLES = {
  favorites: "No favorites yet",
  filtered: "No models found",
  collection: "library.collectionEmpty",
  library: "No models found",
} as const satisfies Record<EmptyReason, string>;

const ICONS = {
  favorites: Star,
  filtered: SearchX,
  collection: Folder,
  library: Box,
} as const satisfies Record<EmptyReason, LucideIcon>;

/** Why nothing is listed, and the reader's next step from here. */
export function LibraryEmpty({
  address,
  access: { canUpload, canUploadHere, deniesUpload },
  navigation,
  filterCount,
  isAdmin,
  onUpload,
}: {
  address: LibraryAddress;
  access: LibraryAccess;
  navigation: LibraryNavigation;
  filterCount: number;
  isAdmin: boolean;
  onUpload: () => void;
}) {
  const reason = emptyReason(address, filterCount);
  if (reason === "collection" && canUploadHere)
    return <LibraryEmptyCollection disabled={!canUpload} onUpload={onUpload} />;
  const descriptions = {
    favorites: "Star a model or multipart set to see it here.",
    filtered: "Try clearing some filters.",
    collection: "library.collectionReadOnlyEmptyHelp",
    library: deniesUpload
      ? "library.nothingSharedHelp"
      : "Upload a model when you're ready, or skim the wiki first if this is a new install.",
  } as const satisfies Record<EmptyReason, string>;
  const actions = {
    favorites: () => (
      <Button type="button" variant="outline" size="xs" onClick={address.toggleFavorites}>
        {uiText("aiSearch.backToLibrary")}
      </Button>
    ),
    filtered: () => (
      <Button type="button" variant="outline" size="xs" onClick={() => navigation.clearFilters()}>
        {uiText("Clear all filters")}
      </Button>
    ),
    collection: () => (
      <Button
        type="button"
        variant="outline"
        size="sm"
        onClick={() => navigation.openCollection(null)}
      >
        {uiText("aiSearch.backToLibrary")}
      </Button>
    ),
    library: () =>
      deniesUpload ? null : (
        <div className="flex flex-wrap items-center justify-center gap-2">
          <GettingStartedReminder />
          <Button type="button" size="sm" disabled={!canUpload} onClick={onUpload}>
            {uiText("Upload files")}
          </Button>
          {canUpload && (
            <Button asChild variant="outline" size="sm">
              <Link href="/inbox">{uiText("Import from URL")}</Link>
            </Button>
          )}
          {isAdmin && (
            <Button asChild variant="outline" size="sm">
              <Link href="/settings">{uiText("Connect folder or NAS")}</Link>
            </Button>
          )}
        </div>
      ),
  } satisfies Record<EmptyReason, () => React.ReactNode>;
  return (
    <EmptyState
      icon={ICONS[reason]}
      title={uiText(TITLES[reason])}
      description={uiText(descriptions[reason])}
      action={actions[reason]()}
      className="flex-1 py-20"
    />
  );
}
