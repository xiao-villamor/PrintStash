import type { PrintJobRead } from "@/types";

type NamedJob = Pick<
  PrintJobRead,
  "id" | "file_id" | "model_id" | "model_name" | "display_name" | "source"
>;

/** What people call a job: its Model, or what the printer said when it was started there. */
export function jobTitle(job: NamedJob): string {
  return (job.source !== "external" && job.model_name) || job.display_name;
}

/** The jobs whose title does not tell them apart: another file of the same Model is listed too. */
export function jobsToTellApart(jobs: readonly NamedJob[]): Set<number> {
  const files = new Map<number, Set<number>>();
  for (const job of jobs) {
    const known = files.get(job.model_id) ?? new Set();
    files.set(job.model_id, known.add(job.file_id));
  }
  return new Set(
    jobs
      .filter((job) => jobTitle(job) !== job.display_name && files.get(job.model_id)!.size > 1)
      .map(({ id }) => id),
  );
}

/** Names a job a printer reports, when it is one of the listed jobs and the same print. */
export function reportedTitle(
  jobs: ReadonlyMap<number, NamedJob>,
  id: number | null,
  reported: string,
): string {
  const job = id === null ? undefined : jobs.get(id);
  return job?.display_name === reported ? jobTitle(job) : reported;
}
