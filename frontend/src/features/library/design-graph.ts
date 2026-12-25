import type { DesignVersionRead } from "@/types";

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
