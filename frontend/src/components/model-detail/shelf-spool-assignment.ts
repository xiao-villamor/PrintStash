export type SpoolCost = readonly [colorMismatches: number, distance: number, remaining: number];

interface Edge {
  to: number;
  reverse: number;
  available: boolean;
  cost: SpoolCost;
}

const zero: SpoolCost = [0, 0, 0];

function cheaper(a: SpoolCost, b: SpoolCost) {
  return (a[0] - b[0] || a[1] - b[1] || a[2] - b[2]) < 0;
}

/**
 * Minimum-cost maximum matching via successive shortest augmenting paths.
 * Lexicographic costs preserve priorities regardless of the range of weights.
 * Input order breaks exact ties. Reverse edges let a later tool displace an
 * earlier choice when doing so supplies more tools or improves the total cost.
 */
export function assignShelfSpools(choices: readonly ReadonlyMap<number, SpoolCost>[]) {
  const ids = [...new Set(choices.flatMap((row) => [...row.keys()]))].sort((a, b) => a - b);
  const firstSpool = choices.length + 1;
  const sink = firstSpool + ids.length;
  const graph: Edge[][] = Array.from({ length: sink + 1 }, () => []);
  const spoolNodes = new Map(ids.map((id, index) => [id, firstSpool + index]));

  function connect(from: number, to: number, cost: SpoolCost) {
    const edge = { to, reverse: graph[to].length, available: true, cost };
    graph[to].push({
      to: from,
      reverse: graph[from].length,
      available: false,
      cost: [-cost[0], -cost[1], -cost[2]],
    });
    graph[from].push(edge);
    return edge;
  }

  for (const node of spoolNodes.values()) connect(node, sink, zero);
  const pairs = choices.map((row, index) => {
    const node = index + 1;
    connect(0, node, zero);
    return [...row.entries()]
      .sort(([a], [b]) => a - b)
      .map(([id, cost]) => ({
        id,
        edge: connect(node, spoolNodes.get(id)!, cost),
      }));
  });

  for (let flow = 0; flow < choices.length; flow++) {
    const distances: (SpoolCost | undefined)[] = [zero];
    const previous: ({ from: number; edge: Edge } | undefined)[] = [];
    for (let pass = 1; pass < graph.length; pass++) {
      let changed = false;
      for (const [from, edges] of graph.entries()) {
        const distance = distances[from];
        if (!distance || from === sink) continue;
        for (const edge of edges) {
          if (!edge.available || edge.to === 0) continue;
          const next: SpoolCost = [
            distance[0] + edge.cost[0],
            distance[1] + edge.cost[1],
            distance[2] + edge.cost[2],
          ];
          const existing = distances[edge.to];
          if (existing && !cheaper(next, existing)) continue;
          distances[edge.to] = next;
          previous[edge.to] = { from, edge };
          changed = true;
        }
      }
      if (!changed) break;
    }
    if (!previous[sink]) break;
    for (let node = sink; node !== 0;) {
      const { from, edge } = previous[node]!;
      edge.available = false;
      graph[edge.to][edge.reverse].available = true;
      node = from;
    }
  }
  return pairs.map((row) => row.find(({ edge }) => !edge.available)?.id ?? null);
}
