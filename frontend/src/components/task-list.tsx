"use client";

import { CodeUnavailable } from "@/components/code-unavailable";
import { taskRow } from "@/components/task-row-loader";
import { Skeleton } from "@/components/ui/skeleton";
import { useUiLocale } from "@/lib/i18n";
import { useOnDemand } from "@/lib/lazy-component";
import { uiText } from "@/lib/locale";
import type { TaskItem } from "@/lib/task-center";
import { needsArchiveReview } from "@/lib/task-center";

export function TaskList({
  tasks,
  onClear,
  compact = false,
  onNavigate,
}: {
  tasks: TaskItem[];
  onClear: () => void;
  compact?: boolean;
  onNavigate?: () => void;
}) {
  useUiLocale();
  return (
    <div
      data-task-panel
      className={
        compact
          ? "w-full"
          : "w-[360px] max-w-[calc(100vw-2rem)] rounded-lg border border-border bg-popover shadow-lg"
      }
    >
      <div className="flex items-center justify-between border-b border-border px-4 py-3">
        <span className="text-sm font-semibold text-foreground">{uiText("Notifications")}</span>
        {tasks.some(
          (task) =>
            (task.status === "completed" || task.status === "failed") && !needsArchiveReview(task),
        ) && (
          <button
            type="button"
            onClick={onClear}
            className="rounded px-1 text-xs font-medium text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {uiText("Clear done")}
          </button>
        )}
      </div>
      {tasks.length === 0 ? (
        <div className="px-4 py-8 text-center text-sm text-muted-foreground">
          {uiText("No active tasks")}
        </div>
      ) : (
        <div
          className={
            compact ? "max-h-64 overflow-y-auto py-2" : "max-h-[420px] overflow-y-auto py-2"
          }
        >
          <TaskRows tasks={tasks} onNavigate={onNavigate} />
        </div>
      )}
    </div>
  );
}

function TaskRows({ tasks, onNavigate }: { tasks: TaskItem[]; onNavigate?: () => void }) {
  const code = useOnDemand(taskRow);
  if (code.status === "failed") return <CodeUnavailable />;
  if (code.status === "ready") {
    const { TaskRow } = code.module;
    return tasks.map((task) => <TaskRow key={task.id} task={task} onNavigate={onNavigate} />);
  }
  return (
    <div aria-busy="true" className="px-4 py-3">
      <Skeleton className="h-10 w-full" />
    </div>
  );
}
