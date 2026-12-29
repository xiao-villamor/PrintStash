/**
 * React reads the task list on every render and compares it by reference, so a
 * list built per read would render forever. The list may change only when a
 * task does.
 */
import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { createTask, listTasks, updateTask } from "@/lib/task-center";
import { useTasks } from "@/lib/use-tasks";

describe("useTasks", () => {
  it("returns the same list until a task changes", () => {
    const id = createTask({ title: "Upload" });
    const { result, rerender } = renderHook(() => useTasks());
    const before = result.current;

    rerender();
    expect(result.current).toBe(before);
    expect(listTasks()).toBe(before);

    act(() => updateTask(id, { progress: 40 }));

    expect(result.current).not.toBe(before);
    expect(result.current.find((task) => task.id === id)?.progress).toBe(40);
  });

  it("shows a task created after the first render", () => {
    const { result } = renderHook(() => useTasks());

    act(() => {
      createTask({ title: "Second upload" });
    });

    expect(result.current.map((task) => task.title)).toContain("Second upload");
  });
});
