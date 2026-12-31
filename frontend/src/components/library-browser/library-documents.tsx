import { Suspense } from "react";
import { lazyImport } from "@/lib/lazy-component";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { CollectionRead } from "@/types";
import type { LibraryAddress } from "./use-library-address";

const DocumentBrowser = lazyImport(() =>
  import("@/components/document-browser").then((module) => ({ default: module.DocumentBrowser })),
);

/** The way back to Models while Documents is open. */
export function LibraryDocumentsNav({ onModels }: { onModels: () => void }) {
  const { t } = useI18n();
  return (
    <div className="flex items-center gap-4 px-4 pt-4 text-sm sm:px-6">
      <button
        type="button"
        className="text-muted-foreground hover:text-foreground"
        onClick={onModels}
      >
        {t("vault.models")}
      </button>
      <span className="font-semibold">{t("vault.documents")}</span>
    </div>
  );
}

function libraryReturnHref({ searchParams }: LibraryAddress): string {
  return searchParams.size ? `/?${searchParams}` : "/";
}

/** The open folder's documents, or the Library's own at the root. */
export function LibraryDocuments({
  collection,
  address,
  canCreate,
}: {
  collection: CollectionRead | null;
  address: LibraryAddress;
  canCreate: boolean;
}) {
  return (
    <Suspense
      fallback={
        <p role="status" className="p-6 text-sm">
          {uiText("Loading...")}
        </p>
      }
    >
      <DocumentBrowser
        collectionId={collection?.id ?? null}
        collectionPath={address.collection}
        filter={{ q: address.searchQuery ?? null, scope: address.scope ?? "all" }}
        returnHref={libraryReturnHref(address)}
        onQueryChange={(q) => address.setParam("q", q || null)}
        onScopeChange={address.setScope}
        canCreate={canCreate}
      />
    </Suspense>
  );
}
