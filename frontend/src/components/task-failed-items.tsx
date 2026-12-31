import { useAuth } from "@/lib/auth-context";
import { getErrorMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import type { TaskItem } from "@/lib/task-center";

const IN_TRASH = "upload_in_trash";
const SET_INCOMPLETE = "archive_set_incomplete";

const ACTION =
  "mt-2 mr-2 inline-block rounded border border-border px-2 py-1 font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

function uploadHref(collection: string | null | undefined): string {
  const search = new URLSearchParams(collection ? { c: collection } : {});
  search.set("upload", "1");
  return `/?${search.toString()}`;
}

/** What a task could not import, with the action that can change each outcome. */
export function TaskFailedItems({ task, onNavigate }: { task: TaskItem; onNavigate?: () => void }) {
  useUiLocale();
  const { user } = useAuth();
  const items = task.failedItems ?? [];
  if (items.length === 0) return null;
  const needsAnotherFile =
    task.jobKind === "ingestion.archive_selection" &&
    items.some(({ reason, retryable }) => !retryable && reason !== SET_INCOMPLETE);
  const needsTrash = user?.is_superuser && items.some(({ reason }) => reason === IN_TRASH);
  return (
    <section className="mt-2 text-xs text-muted-foreground">
      <h4 className="font-medium text-foreground">{uiText("Failed item details")}</h4>
      <ul className="mt-2 space-y-1">
        {items.map((item, index) => (
          <li key={`${item.name}-${index}`} className="break-words">
            <span className="font-medium text-foreground">{item.name}</span>:{" "}
            {getErrorMessage(item.reason)}
          </li>
        ))}
      </ul>
      {needsAnotherFile && (
        <Link href={uploadHref(task.archiveCollection)} onClick={onNavigate} className={ACTION}>
          {uiText("derivatives.replaceFile")}
        </Link>
      )}
      {needsTrash && (
        <Link href="/settings?section=trash" onClick={onNavigate} className={ACTION}>
          {uiText("Open Trash")}
        </Link>
      )}
    </section>
  );
}
