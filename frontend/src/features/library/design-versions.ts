import { queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";
import {
  activateDesignVersion,
  listDesignVersions,
  removeDesignVersion,
} from "@/lib/api/design-versions";
import { queryKeys } from "@/lib/query-client";
import type { DesignVersionPage, DesignVersionRead } from "@/types";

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

/** `?revision=` names the G-code file to inspect, whichever version holds it. */
export function requestedRevisionId(value: string | null): number | null {
  return requestedVersionNumber(value);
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
