import type { FileRead } from "@/types";

export type OrcaProjectTarget = { sourceId: number; fileId: number };

export function editableProjectTarget(
  file: FileRead | undefined,
  files: FileRead[],
  preferLatest = false,
): OrcaProjectTarget | undefined {
  if (!file || file.file_type !== "3mf" || file.is_external) return undefined;
  const sourceId = file.project_source_id ?? file.id;
  if (file.project_source_id !== undefined && !files.some((candidate) => candidate.id === sourceId))
    return undefined;
  if (!preferLatest) return { sourceId, fileId: file.id };
  const head = files.reduce((chosen, candidate) => {
    if (candidate.project_source_id !== sourceId) return chosen;
    return candidate.version > chosen.version ? candidate : chosen;
  }, file);
  return { sourceId, fileId: head.id };
}

export function orcaProjectHref(origin: string, target: OrcaProjectTarget) {
  const request = btoa(
    JSON.stringify({
      origin,
      source_id: target.sourceId,
      file_id: target.fileId,
    }),
  )
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replace(/=+$/, "");
  return `orcaslicer://open-plugin/printstash_orca_plugin?request=${request}`;
}
