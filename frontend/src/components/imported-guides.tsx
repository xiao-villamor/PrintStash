import { useUiLocale } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import type { TaskItem } from "@/lib/task-center";
import type { DocumentsHome } from "@/types";

function documentsHref(home: DocumentsHome): string {
  const search = new URLSearchParams({
    v: "docs",
    c: home.path,
    cid: String(home.collection_id),
  });
  return `/?${search.toString()}`;
}

/** The Documents an import created, under a link to where it saved them. */
export function ImportedGuides({ task, onNavigate }: { task: TaskItem; onNavigate?: () => void }) {
  useUiLocale();
  return (
    <>
      {task.documentsHome && !!task.importedDocuments?.length && (
        <p className="mt-2 text-xs text-muted-foreground">
          <span>
            {uiText(
              task.multipartModelId === undefined
                ? "tasks.guidesInFolder"
                : "tasks.guidesInMultipart",
            )}
          </span>{" "}
          <Link
            href={documentsHref(task.documentsHome)}
            onClick={onNavigate}
            className="wrap-anywhere text-primary underline underline-offset-2"
          >
            {task.documentsHome.label}
          </Link>
        </p>
      )}
      {task.importedDocuments?.map((document) => (
        <Link
          key={document.document_id}
          href={`/documents/${document.document_id}`}
          onClick={onNavigate}
          className="mt-1 block break-words text-xs text-primary underline underline-offset-2"
        >
          {document.name}
        </Link>
      ))}
    </>
  );
}
