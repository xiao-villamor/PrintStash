import { queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";
import {
  activateDesignVersion,
  listDesignVersions,
  removeDesignVersion,
} from "@/lib/api/design-versions";
import { uploadArtifact, type ArtifactUploadProgress } from "@/lib/artifact-upload";
import { queryKeys } from "@/lib/query-client";
import { waitForImportJob } from "@/lib/task-center";
import type { DesignVersionPage, DesignVersionRead, FileRead } from "@/types";

const PAGE = 200;

export function designVersionsKey(modelId: number) {
  return [...queryKeys.model(modelId), "design-versions"] as const;
}

/**
 * The whole history, newest first. A Model's history is small, so the pages
 * are joined once here and the graph never draws an edge to a missing parent.
 */
export function designVersionsOptions(modelId: number, enabled = true) {
  return queryOptions({
    queryKey: designVersionsKey(modelId),
    queryFn: async ({ signal }): Promise<DesignVersionPage> => {
      let page = await listDesignVersions(modelId, { limit: PAGE, signal });
      const items = [...page.items];
      while (page.next_before !== null) {
        page = await listDesignVersions(modelId, {
          limit: PAGE,
          before: page.next_before,
          signal,
        });
        items.push(...page.items);
      }
      return { ...page, items, next_before: null };
    },
    enabled,
    staleTime: 30_000,
    retry: false,
  });
}

export function useDesignVersions(modelId: number, enabled: boolean) {
  return useQuery(designVersionsOptions(modelId, enabled));
}

/** The version named by `?version=<number>`, else the active one. */
export function selectedDesignVersion(
  versions: readonly DesignVersionRead[],
  activeId: number | null,
  requestedNumber: number | null,
): DesignVersionRead | null {
  if (requestedNumber !== null) {
    const requested = versions.find((version) => version.number === requestedNumber);
    if (requested) return requested;
  }
  return versions.find((version) => version.id === activeId) ?? versions[0] ?? null;
}

/** `?version=` holds a positive integer or nothing. */
export function requestedVersionNumber(value: string | null): number | null {
  if (value === null || !/^[1-9]\d{0,8}$/.test(value)) return null;
  return Number(value);
}

/**
 * The files of one version. Before the history has loaded, the active
 * version's files stand in so the page never shows another version's G-code.
 */
export function versionFiles(files: FileRead[], versionId: number | null): FileRead[] {
  return versionId === null ? files : files.filter((file) => file.design_version_id === versionId);
}

/** Refreshes the history and the Model read after a confirmed activation. */
export function useActivateDesignVersion(modelId: number) {
  const client = useQueryClient();
  return useCallback(
    async (versionId: number, expectedActiveVersionId: number) => {
      const page = await activateDesignVersion(modelId, versionId, expectedActiveVersionId);
      client.setQueryData<DesignVersionPage>(designVersionsKey(modelId), (current) =>
        current
          ? {
              ...current,
              active_design_version_id: page.active_design_version_id,
              items: current.items.map((item) => ({
                ...item,
                is_active: item.id === page.active_design_version_id,
              })),
            }
          : current,
      );
      await Promise.all([
        client.invalidateQueries({ queryKey: queryKeys.model(modelId), exact: true }),
        client.invalidateQueries({ queryKey: designVersionsKey(modelId), exact: true }),
        client.invalidateQueries({ queryKey: queryKeys.models, exact: false, refetchType: "none" }),
      ]);
      return page;
    },
    [client, modelId],
  );
}

/** Removes a version, then reloads the history and the Model read. */
export function useRemoveDesignVersion(modelId: number) {
  const client = useQueryClient();
  return useCallback(
    async (versionId: number, confirmStorageRisk = false) => {
      await removeDesignVersion(modelId, versionId, confirmStorageRisk);
      await Promise.all([
        client.invalidateQueries({ queryKey: queryKeys.model(modelId), exact: true }),
        client.invalidateQueries({ queryKey: designVersionsKey(modelId), exact: true }),
      ]);
    },
    [client, modelId],
  );
}

/** Versions no other version is based on: the newest of each branch. */
export function branchTips(versions: readonly DesignVersionRead[]): Set<number> {
  const based = new Set(versions.flatMap((version) => version.parents.map((parent) => parent.id)));
  return new Set(versions.filter((version) => !based.has(version.id)).map((version) => version.id));
}

/**
 * Only a version nothing depends on can be removed: not the active one, not
 * one another version is based on, and not one with G-code or prints. The
 * server decides; this only hides a request that would be refused.
 */
export function removableVersion(version: DesignVersionRead, tips: ReadonlySet<number>): boolean {
  return (
    !version.is_active &&
    tips.has(version.id) &&
    version.gcode_count === 0 &&
    version.prints.completed + version.prints.failed === 0
  );
}

/**
 * The pair Compare opens with for the selected version: the active one, or
 * for the active version its parent, or the newest other version when it has
 * none. The older of the two is the reference, so what a later version added
 * reads as added whichever of the two was selected.
 */
export function comparisonFor(
  selected: DesignVersionRead,
  active: DesignVersionRead | null,
  versions: readonly DesignVersionRead[],
): { reference: DesignVersionRead; compare: DesignVersionRead } | null {
  const others = versions.filter((version) => version.id !== selected.id);
  const other =
    active && active.id !== selected.id
      ? active
      : (others.find((version) => version.id === selected.parents[0]?.id) ??
        others.reduce<DesignVersionRead | null>(
          (newest, version) => (newest && newest.number > version.number ? newest : version),
          null,
        ));
  if (!other) return null;
  return other.number < selected.number
    ? { reference: other, compare: selected }
    : { reference: selected, compare: other };
}

/**
 * The newest version, newer than the active one, that has printed well:
 * more successful prints than failed ones, and G-code to print. Activating it
 * stays the operator's decision; this only names the candidate.
 */
export function activationSuggestion(
  versions: readonly DesignVersionRead[],
  activeId: number | null,
): DesignVersionRead | null {
  const active = versions.find((version) => version.id === activeId);
  if (!active) return null;
  return (
    [...versions]
      .sort((a, b) => b.number - a.number)
      .find(
        (version) =>
          version.number > active.number &&
          version.archived_at === null &&
          version.gcode_count > 0 &&
          version.prints.completed > version.prints.failed,
      ) ?? null
  );
}

export interface DesignVersionDraft {
  file: File;
  parentIds: number[];
  label: string;
  notes: string;
}

/**
 * Publish geometry as a new version through the resumable upload. The server
 * revalidates permission and parents when the upload is applied, and the
 * version appears only once its file is stored.
 */
export async function publishDesignVersion(
  modelId: number,
  draft: DesignVersionDraft,
  onProgress?: (progress: ArtifactUploadProgress) => void,
): Promise<void> {
  const status = await uploadArtifact(
    draft.file,
    {
      purpose: "design_version",
      target_role: "model_design_version",
      target_id: String(modelId),
      parent_version_ids: draft.parentIds,
      version_label: draft.label.trim() || undefined,
      version_notes: draft.notes.trim() || undefined,
    },
    { onProgress },
  );
  if (status.state === "failed") throw new Error(status.error_code ?? "upload_failed");
  if (status.state === "completed" || !status.job_id) return;
  const job = await waitForImportJob(status.job_id);
  if (job.state === "failed" || job.state === "cancelled") {
    throw new Error(job.error || "design_version_failed");
  }
}

export interface GraphNode {
  version: DesignVersionRead;
  row: number;
  lane: number;
}

export interface GraphEdge {
  childRow: number;
  parentRow: number;
  /** The child's lane, the lane the edge travels down, and the parent's lane. */
  fromLane: number;
  viaLane: number;
  toLane: number;
  /** A second or later parent: drawn as a merge. */
  merge: boolean;
}

export interface DesignGraph {
  nodes: GraphNode[];
  edges: GraphEdge[];
  lanes: number;
}

/**
 * Lay the history out as rows, newest first, with Git-style lanes. Each lane
 * carries the edge to a parent not yet drawn. A version takes the first lane
 * waiting for it; other lanes waiting for it converge there. A first parent
 * continues the child's lane, and a later parent joins the lane already
 * waiting for it or opens a new one.
 * Parents outside the given versions are not drawn.
 */
export function layoutDesignGraph(versions: readonly DesignVersionRead[]): DesignGraph {
  const ordered = [...versions].sort((a, b) => b.number - a.number);
  const rowOf = new Map(ordered.map((version, row) => [version.id, row]));
  const lanes: (number | null)[] = [];
  const nodes: GraphNode[] = [];
  const pending: {
    childRow: number;
    fromLane: number;
    viaLane: number;
    parentId: number;
    merge: boolean;
  }[] = [];
  const laneOf = new Map<number, number>();
  const free = () => {
    const index = lanes.indexOf(null);
    if (index >= 0) return index;
    lanes.push(null);
    return lanes.length - 1;
  };
  ordered.forEach((version, row) => {
    let lane = lanes.indexOf(version.id);
    if (lane < 0) lane = free();
    for (let index = 0; index < lanes.length; index += 1) {
      if (lanes[index] === version.id) lanes[index] = null;
    }
    laneOf.set(version.id, lane);
    nodes.push({ version, row, lane });
    const parents = version.parents.filter((parent) => rowOf.has(parent.id));
    parents.forEach((parent, position) => {
      let via: number;
      if (position === 0) {
        // The first parent continues this lane; lanes meet again at the parent.
        via = lane;
        lanes[lane] = parent.id;
      } else {
        const waiting = lanes.indexOf(parent.id);
        via = waiting >= 0 ? waiting : free();
        lanes[via] = parent.id;
      }
      pending.push({
        childRow: row,
        fromLane: lane,
        viaLane: via,
        parentId: parent.id,
        merge: position > 0,
      });
    });
  });
  const edges = pending.map(({ parentId, ...edge }) => ({
    ...edge,
    parentRow: rowOf.get(parentId)!,
    toLane: laneOf.get(parentId)!,
  }));
  return { nodes, edges, lanes: Math.max(1, lanes.length) };
}
