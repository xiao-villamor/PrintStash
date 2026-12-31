import { ArrowUpRight, FileText, Loader2 } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { MODEL_DOCUMENT_PAGE_SIZE } from "@/lib/api/documents";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { useSharedDocuments } from "@/lib/queries/documents";
import type { SharedDocument } from "@/types";

export function SharedDocuments({
  modelId,
  collectionId,
}: {
  modelId: number;
  collectionId: number;
}) {
  useUiLocale();
  const [offset, setOffset] = useState(0);
  const documents = useSharedDocuments(modelId, collectionId, offset);
  if (documents.isError)
    return (
      <div role="alert" className="mt-4 space-y-3 text-sm text-destructive">
        <p>{userMessage(documents.error)}</p>
        <Button variant="outline" size="sm" onClick={() => void documents.refetch()}>
          {uiText("Retry")}
        </Button>
      </div>
    );
  if (documents.isPending)
    return (
      <div aria-busy="true" className="mt-4 flex justify-center">
        <Loader2 className="size-5 animate-spin text-muted-foreground" aria-hidden />
      </div>
    );
  if (!documents.data.length && offset === 0) return null;
  const more = documents.data.length > MODEL_DOCUMENT_PAGE_SIZE;
  const groups = new Map<number, SharedDocument[]>();
  for (const doc of documents.data.slice(0, MODEL_DOCUMENT_PAGE_SIZE)) {
    const group = groups.get(doc.collection_id);
    if (group) group.push(doc);
    else groups.set(doc.collection_id, [doc]);
  }
  return (
    <div className="mt-6 min-w-0 space-y-5">
      {Array.from(groups, ([id, group]) => (
        <section key={id}>
          <h2 className="mb-3 text-sm font-medium wrap-anywhere text-muted-foreground">
            {uiText("documents.sharedFrom", { collection: group[0].collection_name })}
          </h2>
          <div className="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card">
            {group.map((doc) => (
              <Link
                key={doc.id}
                href={`/documents/${doc.id}`}
                className="flex items-center gap-3 px-4 py-3 text-sm font-medium hover:bg-muted focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
              >
                <FileText className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                <span className="min-w-0 flex-1 wrap-anywhere">{doc.name}</span>
                <ArrowUpRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
              </Link>
            ))}
          </div>
        </section>
      ))}
      {(offset > 0 || more) && (
        <div className="flex justify-end gap-2">
          <Button
            variant="outline"
            size="xs"
            disabled={offset === 0}
            onClick={() => setOffset(offset - MODEL_DOCUMENT_PAGE_SIZE)}
          >
            {uiText("Previous")}
          </Button>
          <Button
            variant="outline"
            size="xs"
            disabled={!more}
            onClick={() => setOffset(offset + MODEL_DOCUMENT_PAGE_SIZE)}
          >
            {uiText("Next")}
          </Button>
        </div>
      )}
    </div>
  );
}
