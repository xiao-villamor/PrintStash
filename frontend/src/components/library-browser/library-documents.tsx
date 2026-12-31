import { Suspense } from "react";
import { lazyImport } from "@/lib/lazy-component";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { CollectionRead } from "@/types";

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

/** The open folder's documents, or the Library's own at the root. */
export function LibraryDocuments({
  collection,
  path,
  canCreate,
}: {
  collection: CollectionRead | null;
  path: string | null;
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
        collectionPath={path}
        canCreate={canCreate}
      />
    </Suspense>
  );
}
