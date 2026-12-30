import type { JobPriority, PrintJobRead } from "@/types";

/** The turn of a waiting job among those of its priority, from one. */
export function lanePosition(queued: readonly PrintJobRead[], job: PrintJobRead): number {
  const lane = queued.filter(
    (other) => (other.priority ?? "normal") === (job.priority ?? "normal"),
  );
  const index = lane.findIndex(({ id }) => id === job.id);
  return index === -1 ? job.queue_position : index + 1;
}

/** The jobs a filter leaves, each with its place in its full priority lane. */
export function visibleQueue(queued: PrintJobRead[], matches: (job: PrintJobRead) => boolean) {
  const sizes = { low: 0, normal: 0, rush: 0 } satisfies Record<JobPriority, number>;
  const jobs: PrintJobRead[] = [];
  const indices: number[] = [];
  for (const job of queued) {
    const index = sizes[job.priority ?? "normal"]++;
    if (matches(job)) {
      jobs.push(job);
      indices.push(index);
    }
  }
  return { jobs, indices, sizes };
}
