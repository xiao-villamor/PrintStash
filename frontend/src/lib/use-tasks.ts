import { useSyncExternalStore } from "react";
import { listTasks, subscribeTasks, type TaskItem } from "@/lib/task-center";

export function useTasks(): TaskItem[] {
  return useSyncExternalStore(subscribeTasks, listTasks, listTasks);
}
