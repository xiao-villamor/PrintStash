export function parseSeed(value: string) {
  if (!/^(0|[1-9]\d{0,9})$/.test(value) || Number(value) > 0xffff_ffff) {
    throw new Error("Expected an unsigned 32-bit seed");
  }
  return Number(value);
}

export function journey(seed: number, minimal: boolean) {
  let state = seed;
  function choose<T>(choices: readonly T[]): T {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return choices[state % choices.length];
  }
  const delay = choose([0, 60, 160]);
  const prefix = choose([
    ["reload-root"],
    ["reload-root", "reload-root"],
    ["history-root", "reload-root"],
  ] as const);
  const suffix = choose([
    ["back", "forward"],
    ["reload", "back", "forward"],
  ] as const);
  const core = ["link", "cancel", "reload"] as const;
  return { delay, actions: minimal ? core : [...prefix, ...core, ...suffix] };
}

export type Outcome = "passed" | "reopened" | "other";

export async function confirmReopening(replay: () => Promise<Outcome>) {
  for (let attempt = 0; attempt < 3; attempt++) {
    if ((await replay()) !== "reopened") return false;
  }
  return true;
}
